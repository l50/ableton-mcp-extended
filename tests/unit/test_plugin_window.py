"""capture_device_window: open or find a plug-in window, capture it by window id, put it back.

The socket, accessibility (the JXA driver), the window list and screencapture are all faked
(tests/unit/plugin_window_fakes.py); nothing here starts osascript or screencapture, and
tests/conftest.py would stop it if it tried.
"""

import os
import subprocess

import pytest

from MCP_Server import live_plugin_window as pw
from tests.unit.plugin_window_fakes import (
    AU,
    LIVE,
    TERMINAL,
    VST,
    Device,
    FakeCapturer,
    FakeLive,
    FakePluginUI,
    PluginWorld,
    deps,
    png_bytes,
)

LIVE_BUNDLE = "com.ableton.live"


def run(world, track=1, device=1, tmp_path=None, ui=None, live=None, capturer=None, **kw):
    d = deps(world, ui=ui, live=live, capturer=capturer, tmp_dir=tmp_path)
    return pw.capture_device_window(track, device, **kw, **d), d


def pngs_in(directory):
    return [n for n in os.listdir(directory) if n.endswith(".png")]


# ── capturing ────────────────────────────────────────────────────


def test_captures_a_vst_window_by_its_window_id(tmp_path):
    world = PluginWorld()
    out = tmp_path / "amp.png"
    reply, d = run(world, 1, 1, tmp_path, output_path=str(out))
    assert reply["ok"] is True, reply
    window_id = reply["window"]["id"]
    assert d["capturer"].calls[0][0] == window_id
    assert reply["path"] == str(out) and out.read_bytes() == png_bytes()
    assert reply["device"] == {"track_index": 1, "track": "Guitar", "device_index": 1,
                               "name": "Amp Sim", "class_name": VST, "format": "VST"}
    assert reply["requested"]["track_index"] == 1 and reply["requested"]["device_index"] == 1
    assert reply["title"] == "Amp Sim/Guitar" and reply["window"]["title"] == reply["title"]


def test_captures_an_au_window(tmp_path):
    world = PluginWorld()
    reply, _ = run(world, 2, 1, tmp_path, output_path=str(tmp_path / "bass.png"))
    assert reply["ok"] is True, reply
    assert reply["device"]["format"] == "AU" and reply["device"]["class_name"] == AU
    assert reply["title"] == "Bass Synth/Bass"


def test_reply_gives_the_window_title_and_size_title_and_size(tmp_path):
    world = PluginWorld()
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["title"] == "Amp Sim/Guitar"
    assert reply["size"] == {"width_px": 480, "height_px": 320}
    assert (reply["window"]["width"], reply["window"]["height"]) == (480, 320)


def test_the_default_location_is_a_temporary_folder_of_the_tools_own(tmp_path):
    world = PluginWorld()
    reply, _ = run(world, 1, 1, tmp_path)
    assert reply["ok"] is True, reply
    folder = os.path.dirname(reply["path"])
    assert os.path.dirname(folder) == str(tmp_path)
    assert os.path.basename(folder).startswith("ableton-plugin-window-")
    assert os.path.exists(reply["path"]) and reply["path"].endswith(".png")


def test_the_window_is_found_by_the_opening_button_not_by_being_frontmost(tmp_path):
    world = PluginWorld()
    world.windows.append({"id": 3999, "title": "Amp Sim/Keys", "track": 2, "device": 0,
                          "pid": LIVE["pid"], "x": 0, "y": 0, "w": 480, "h": 320})
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is True, reply
    assert d["capturer"].calls[0][0] != 3999


def test_a_window_of_another_app_is_never_chosen(tmp_path):
    world = PluginWorld(title_style="device")
    world.foreign.append({"id": 8888, "name": "Amp Sim", "x": 0, "y": 0, "w": 480, "h": 320,
                          "layer": 0, "onscreen": True})
    world.open_window(0, 0)
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"), leave_open=True)
    assert reply["ok"] is True, reply
    assert d["capturer"].calls[0][0] == world.window_for(0, 0)["id"]
    assert 8888 not in [c[0] for c in d["capturer"].calls]


# ── the window found already open, left open, closed ────────────


def test_a_window_found_open_is_captured_without_pressing_any_button(tmp_path):
    world = PluginWorld()
    world.open_window(0, 0)
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is True, reply
    assert reply["window"]["was_open"] is True
    assert "pw_press_device_button" not in [c["op"] for c in d["driver"].calls]
    assert d["capturer"].calls[0][0] == world.window_for(0, 0)["id"]


def test_the_default_puts_a_window_it_opened_back_closed(tmp_path):
    world = PluginWorld()
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is True
    assert reply["window"] == {**reply["window"], "was_open": False, "open_after": False,
                               "left": "closed"}
    assert world.open_pairs() == []


def test_the_default_leaves_a_window_found_open_open(tmp_path):
    world = PluginWorld()
    world.open_window(0, 0)
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["window"]["open_after"] is True and reply["window"]["left"] == "open"
    assert world.open_pairs() == [(0, 0)]


def test_leave_open_true_leaves_a_window_it_opened_open_and_reads_it_back(tmp_path):
    world = PluginWorld()
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"), leave_open=True)
    assert reply["ok"] is True
    assert reply["window"]["open_after"] is True and reply["window"]["left"] == "open"
    assert world.open_pairs() == [(0, 0)]


def test_leave_open_false_closes_a_window_found_open_and_reads_it_back(tmp_path):
    world = PluginWorld()
    world.open_window(0, 0)
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"), leave_open=False)
    assert reply["ok"] is True
    assert reply["window"]["was_open"] is True and reply["window"]["open_after"] is False
    assert world.open_pairs() == []


def test_a_window_that_stays_open_when_it_should_close_makes_the_reply_not_ok(tmp_path):
    world = PluginWorld()
    world.close_fails = True
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"), leave_open=False)
    assert reply["ok"] is False
    assert "still open" in reply["error"]
    assert reply["window"]["open_after"] is True


# ── two windows at once, look-alike windows ─────────────────────


@pytest.mark.parametrize("wanted", [(1, 1), (3, 1)])
def test_two_windows_open_each_request_gets_its_own_device_window(tmp_path, wanted):
    world = PluginWorld(title_style="device")          # two "Amp Sim" windows, same title
    world.open_window(0, 0)
    world.open_window(2, 0)
    reply, d = run(world, *wanted, tmp_path, output_path=str(tmp_path / "a.png"), leave_open=True)
    assert reply["ok"] is True, reply
    captured = d["capturer"].calls[0][0]
    assert captured == world.window_for(wanted[0] - 1, wanted[1] - 1)["id"]
    assert sorted(world.open_pairs()) == [(0, 0), (2, 0)]
    assert any("closing and reopening" in m for m in reply["matched_on"])


def test_two_windows_with_distinct_titles_are_told_apart_by_title(tmp_path):
    world = PluginWorld(title_style="device_track")
    world.open_window(0, 0)
    world.open_window(1, 0)
    reply, d = run(world, 2, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is True, reply
    assert d["capturer"].calls[0][0] == world.window_for(1, 0)["id"]
    assert "pw_press_device_button" not in [c["op"] for c in d["driver"].calls]
    assert any("title" in m for m in reply["matched_on"])


def test_wrong_window_refused_when_the_window_cannot_be_identified(tmp_path):
    """Open per the button, but the window list shows nothing that can be tied to the device."""
    world = PluginWorld(title_style="device")
    world.open_window(0, 0)
    world.open_window(2, 0)
    world.close_fails = True            # toggling cannot tell the look-alikes apart
    out = tmp_path / "a.png"
    reply, d = run(world, 1, 1, tmp_path, output_path=str(out), leave_open=True)
    assert reply["ok"] is False
    assert "path" not in reply and not out.exists()
    assert d["capturer"].calls == []
    assert "cannot tell which window" in reply["error"]
    assert pngs_in(tmp_path) == []


def test_wrong_window_refused_when_one_press_opens_two_windows(tmp_path):
    world = PluginWorld()
    world.opens_two = True
    out = tmp_path / "a.png"
    reply, d = run(world, 1, 1, tmp_path, output_path=str(out))
    assert reply["ok"] is False and not out.exists()
    assert d["capturer"].calls == []
    assert "2 new windows" in reply["error"]


def test_wrong_window_refused_when_no_window_of_the_device_can_be_found_open(tmp_path):
    """The device's button says its window is open but Live shows no plug-in window."""
    world = PluginWorld()
    world.open_window(0, 0)
    world.windows[0]["pid"] = 999          # the only window belongs to another process
    out = tmp_path / "a.png"
    reply, d = run(world, 1, 1, tmp_path, output_path=str(out))
    assert reply["ok"] is False and not out.exists()
    assert d["capturer"].calls == []
    assert "cannot tell which window" in reply["error"]


# ── the capture is a real PNG ───────────────────────────────────


@pytest.mark.parametrize("kind", ["empty", "truncated", "not_png", "tiny"])
def test_invalid_png_is_refused_with_no_file_left_and_the_window_put_back(tmp_path, kind):
    world = PluginWorld()
    out = tmp_path / "a.png"
    reply, d = run(world, 1, 1, tmp_path, capturer=FakeCapturer(world, kind=kind),
                   output_path=str(out))
    assert reply["ok"] is False
    assert "path" not in reply and not out.exists()
    assert pngs_in(tmp_path) == [] and not any(
        n.startswith("ableton-plugin-window-") and os.listdir(tmp_path / n)
        for n in os.listdir(tmp_path))
    assert world.open_pairs() == []            # the window it opened is closed again
    assert "PNG" in reply["error"]


def test_a_capture_that_raises_leaves_no_file_and_restores_the_state(tmp_path):
    world = PluginWorld(selected=(2,))
    out = tmp_path / "a.png"
    reply, _ = run(world, 1, 1, tmp_path, capturer=FakeCapturer(world, fail_on={1}),
                   output_path=str(out))
    assert reply["ok"] is False and not out.exists()
    assert world.selected == [2] and world.open_pairs() == []
    assert reply["selection"]["restored"] is True


# ── never overwrite, output path ────────────────────────────────


def test_no_overwrite_of_an_existing_file_and_nothing_touched(tmp_path):
    world = PluginWorld()
    out = tmp_path / "a.png"
    out.write_bytes(b"precious")
    reply, d = run(world, 1, 1, tmp_path, output_path=str(out))
    assert reply["ok"] is False and "already exists" in reply["error"]
    assert out.read_bytes() == b"precious"
    assert d["driver"].calls == [] and d["live"].calls == []


def test_no_overwrite_unless_asked(tmp_path):
    world = PluginWorld()
    out = tmp_path / "a.png"
    out.write_bytes(b"old")
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(out), overwrite=True)
    assert reply["ok"] is True, reply
    assert out.read_bytes() == png_bytes()


@pytest.mark.parametrize("bad", ["a.txt", "a", ""])
def test_the_output_path_must_be_a_png_file(tmp_path, bad):
    world = PluginWorld()
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / bad) if bad else bad)
    assert reply["ok"] is False and d["driver"].calls == []


def test_the_output_folder_must_exist(tmp_path):
    world = PluginWorld()
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "nope" / "a.png"))
    assert reply["ok"] is False and "folder" in reply["error"]
    assert d["driver"].calls == []


# ── what the device is ──────────────────────────────────────────


def test_not_a_plugin_is_a_clear_error_and_nothing_is_clicked(tmp_path):
    world = PluginWorld()
    reply, d = run(world, 2, 2, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False
    assert "not a plug-in" in reply["error"] and "Reverb" in reply["error"]
    assert d["driver"].inputs() == []


def test_a_device_index_out_of_range_is_a_clear_error(tmp_path):
    world = PluginWorld()
    reply, d = run(world, 1, 6, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False and "no device 6" in reply["error"]
    assert d["driver"].inputs() == []


def test_a_track_index_out_of_range_is_a_clear_error(tmp_path):
    world = PluginWorld()
    reply, _ = run(world, 10, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False


@pytest.mark.parametrize("track, device, expected", [
    (0, 1, "track_index must be >= 1 (1-based), got 0"),
    (1, 0, "device_index must be >= 1 (1-based), got 0"),
    (-1, 1, "track_index must be >= 1 (1-based), got -1"),
    (1, -1, "device_index must be >= 1 (1-based), got -1"),
    ("1", 1, "track_index must be a 1-based integer"),
    (1, 1.5, "device_index must be a 1-based integer"),
    (True, 1, "track_index must be a 1-based integer"),
])
def test_arguments_must_be_one_based_integers(tmp_path, track, device, expected):
    world = PluginWorld()
    reply, d = run(world, track, device, tmp_path)
    assert reply["ok"] is False
    assert expected in reply["error"]
    assert d["driver"].calls == [] and d["live"].calls == []


def test_tracks_with_the_same_name_are_told_apart_by_their_position(tmp_path):
    world = PluginWorld(tracks=[("Gtr", [Device("Amp", VST)]), ("Gtr", [Device("Amp", VST)])],
                        selected=(0,))
    reply, d = run(world, 2, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is True, reply
    assert [c["index"] for c in d["driver"].calls if c["op"] == "pw_select_track"] == [1, 0]
    assert world.selected == [0]


def test_a_window_that_will_not_open_is_a_clear_error_and_the_state_is_restored(tmp_path):
    world = PluginWorld(selected=(2,))
    world.open_fails = True
    out = tmp_path / "a.png"
    reply, d = run(world, 1, 1, tmp_path, output_path=str(out))
    assert reply["ok"] is False and not out.exists()
    assert "did not open" in reply["error"]
    assert world.selected == [2] and reply["selection"]["restored"] is True
    assert d["capturer"].calls == []


def test_a_device_button_that_cannot_be_found_is_a_clear_error(tmp_path):
    world = PluginWorld()
    ui = FakePluginUI(world)
    ui.op_pw_device_button = lambda device_index, device_name: {"ok": True, "found": False}
    reply, _ = run(world, 1, 1, tmp_path, ui=ui, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False and "window button" in reply["error"]
    assert world.selected == [0]


# ── refusing to drive an unsafe Live ────────────────────────────


@pytest.mark.parametrize("state", [{"key_map": True}, {"midi_map": True},
                                   {"dialogs": [{"name": "Save", "subrole": "AXDialog",
                                                 "modal": True, "sheets": 0, "texts": [],
                                                 "buttons": []}]}])
def test_unsafe_ui_refuses_and_clicks_nothing(tmp_path, state):
    world = PluginWorld()
    ui = FakePluginUI(world, **state)
    reply, d = run(world, 1, 1, tmp_path, ui=ui, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False and reply["unsafe_reasons"]
    assert ui.inputs() == [] and d["capturer"].calls == []
    assert world.selected == [0]


def test_unsafe_ui_when_live_is_playing_refuses(tmp_path):
    world = PluginWorld()
    world.playing = True
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False and d["driver"].inputs() == []
    assert "playing" in " ".join(reply["unsafe_reasons"])


def test_the_guard_runs_before_the_first_ui_input(tmp_path):
    world = PluginWorld()
    reply, d = run(world, 3, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    ops = [c["op"] for c in d["driver"].calls]
    assert ops.index("ui_state") < ops.index("pw_select_track")


# ── the selection ───────────────────────────────────────────────


def test_selection_restored_after_opening_a_device_on_another_track(tmp_path):
    world = PluginWorld(selected=(1,))
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is True, reply
    assert world.selected == [1]
    assert reply["selection"] == {"before": ["Bass"], "after": ["Bass"], "restored": True}


def test_selection_not_touched_when_the_track_is_already_selected(tmp_path):
    world = PluginWorld(selected=(0,))
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert "pw_select_track" not in [c["op"] for c in d["driver"].calls]
    assert reply["selection"]["restored"] is True


def test_selection_that_cannot_be_put_back_makes_the_reply_not_ok(tmp_path):
    world = PluginWorld(selected=(1,))
    ui = FakePluginUI(world)
    original = ui.op_pw_select_track
    state = {"n": 0}

    def flaky(index):
        state["n"] += 1
        if state["n"] == 2:
            world.select_fails = True
        return original(index)

    ui.op_pw_select_track = flaky
    reply, _ = run(world, 1, 1, tmp_path, ui=ui, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False
    assert reply["selection"]["restored"] is False and "selection" in reply["error"]
    assert "Bass" in reply["state_left"]


def test_selection_restored_when_a_step_fails_midway(tmp_path):
    world = PluginWorld(selected=(2,))
    reply, _ = run(world, 1, 1, tmp_path, capturer=FakeCapturer(world, kind="empty"),
                   output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False and world.selected == [2]


def test_several_selected_tracks_cannot_be_put_back_and_are_refused_up_front(tmp_path):
    world = PluginWorld(selected=(0, 1))
    reply, d = run(world, 3, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False and "which single track is selected" in reply["error"]
    assert d["driver"].inputs() == []


# ── no input outside Live ───────────────────────────────────────


def test_input_record_has_every_input_aimed_at_live_and_no_mouse_click(tmp_path):
    world = PluginWorld(selected=(1,))
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    sent = reply["input"]["sent"]
    assert sent and all(item["target_bundle"] == LIVE_BUNDLE for item in sent)
    assert reply["input"]["mouse_clicks"] == 0
    assert {item["op"] for item in sent} >= {"pw_select_track", "pw_press_device_button"}
    assert not any(c["op"] in ("click", "key") for c in d["driver"].calls)


def test_input_record_shows_frontmost_and_pointer_before_and_after(tmp_path):
    world = PluginWorld()
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["frontmost"] == {"before": TERMINAL, "after": TERMINAL, "restored": True,
                                  "live_took_focus": True}
    assert reply["input"]["pointer_before"] == reply["input"]["pointer_after"]
    assert reply["input"]["pointer_unmoved"] is True


def test_the_frontmost_app_is_put_back_when_live_took_focus(tmp_path):
    world = PluginWorld()
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert world.front == TERMINAL
    activations = [c for c in d["driver"].calls if c["op"] == "pw_activate"]
    assert [a["pid"] for a in activations] == [TERMINAL["pid"]]
    assert reply["input"]["activated_back"] == TERMINAL["name"]


def test_no_activation_when_live_was_frontmost_all_along(tmp_path):
    world = PluginWorld(front=LIVE)
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert "pw_activate" not in [c["op"] for c in d["driver"].calls]
    assert reply["frontmost"]["restored"] is True


def test_a_frontmost_app_that_cannot_be_put_back_makes_the_reply_not_ok(tmp_path):
    world = PluginWorld()
    world.restore_front_fails = True
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False and reply["frontmost"]["restored"] is False
    assert "frontmost" in reply["error"] and reply["path"]       # the capture itself succeeded


def test_a_moved_pointer_is_reported_without_failing_the_capture(tmp_path):
    world = PluginWorld()
    world.pointer_moves = True
    reply, _ = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is True and reply["input"]["pointer_unmoved"] is False
    assert any("pointer" in w for w in reply["warnings"])


def test_capture_works_while_live_is_not_the_frontmost_application(tmp_path):
    world = PluginWorld(front=TERMINAL)
    world.live_steals_front = False        # opening the window does not bring Live forward
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is True and reply["frontmost"]["live_took_focus"] is False
    assert d["capturer"].calls and world.front == TERMINAL


# ── the capture command: window id only ─────────────────────────


class Recorder:
    def __init__(self, returncode=0, write=True):
        self.calls = []
        self.returncode = returncode
        self.write = write

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        if self.write:
            with open(argv[-1], "wb") as f:
                f.write(png_bytes())
        return subprocess.CompletedProcess(argv, self.returncode, "", "could not create image")


def test_window_id_only_the_capture_command_names_a_window_and_no_screen_or_region(tmp_path):
    runner = Recorder()
    pw.ScreenCapturer(runner=runner).capture(4321, str(tmp_path / "w.png"))
    argv, _ = runner.calls[0]
    assert argv[0] == "screencapture" and "-l4321" in argv
    assert not set(argv) & {"-R", "-s", "-i", "-m", "-w", "-c", "-C", "-V", "-S"}
    assert argv[-1] == str(tmp_path / "w.png") and argv.count(str(tmp_path / "w.png")) == 1
    assert [a for a in argv if a.startswith("-l")] == ["-l4321"]


def test_window_id_only_the_window_id_must_be_a_positive_integer(tmp_path):
    runner = Recorder()
    for bad in (0, -3, "12; rm", 1.5, None, True):
        with pytest.raises(pw.PluginWindowError):
            pw.ScreenCapturer(runner=runner).capture(bad, str(tmp_path / "w.png"))
    assert runner.calls == []


def test_window_id_only_a_failing_screencapture_is_an_error(tmp_path):
    with pytest.raises(pw.PluginWindowError, match="could not create image"):
        pw.ScreenCapturer(runner=Recorder(returncode=1, write=False)).capture(
            7, str(tmp_path / "w.png"))


def test_window_id_only_a_capture_that_writes_nothing_is_an_error(tmp_path):
    with pytest.raises(pw.PluginWindowError, match="wrote no file"):
        pw.ScreenCapturer(runner=Recorder(write=False)).capture(7, str(tmp_path / "w.png"))


def test_window_id_only_a_missing_screencapture_is_an_error(tmp_path):
    def missing(argv, **kw):
        raise FileNotFoundError("screencapture")

    with pytest.raises(pw.PluginWindowError, match="macOS"):
        pw.ScreenCapturer(runner=missing).capture(7, str(tmp_path / "w.png"))


def test_window_id_only_a_screencapture_that_hangs_is_an_error(tmp_path):
    def hangs(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 10)

    with pytest.raises(pw.PluginWindowError, match="timed out"):
        pw.ScreenCapturer(runner=hangs).capture(7, str(tmp_path / "w.png"))


# ── png validation ──────────────────────────────────────────────


def test_validate_png_reads_the_size(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(png_bytes(321, 123))
    assert pw.validate_png(str(p)) == (321, 123)


@pytest.mark.parametrize("kind, words", [("empty", "empty"), ("truncated", "truncated"),
                                         ("not_png", "not a PNG"), ("tiny", "implausibly small")])
def test_validate_png_refuses_broken_files(tmp_path, kind, words):
    p = tmp_path / "a.png"
    p.write_bytes(png_bytes(kind=kind))
    with pytest.raises(pw.PluginWindowError, match=words):
        pw.validate_png(str(p))


def test_validate_png_refuses_a_missing_file(tmp_path):
    with pytest.raises(pw.PluginWindowError, match="no file"):
        pw.validate_png(str(tmp_path / "gone.png"))


def test_validate_png_refuses_an_implausibly_large_size(tmp_path):
    p = tmp_path / "a.png"
    p.write_bytes(png_bytes(40, 40)[:16] + (60000).to_bytes(4, "big") + png_bytes(40, 40)[20:])
    with pytest.raises(pw.PluginWindowError):
        pw.validate_png(str(p))


# ── while_playing ───────────────────────────────────────────────


def playing_run(world, spec, tmp_path, **kw):
    out = kw.pop("output_path", str(tmp_path / "seq.png"))
    return run(world, 1, 1, tmp_path, while_playing=spec, output_path=out, **kw)


def test_while_playing_captures_a_numbered_sequence_between_two_beats(tmp_path):
    world = PluginWorld(playhead=1.0, tempo=120.0)           # 2 beats per second
    world.capture_seconds = 0.0
    reply, d = playing_run(world, (4, 8, 2), tmp_path)
    assert reply["ok"] is True, reply
    frames = reply["frames"]
    assert [f["frame"] for f in frames] == list(range(1, len(frames) + 1)) and len(frames) >= 4
    assert [os.path.basename(f["path"]) for f in frames][:2] == ["seq-0001.png", "seq-0002.png"]
    assert all(os.path.exists(f["path"]) for f in frames)
    assert reply["path"] == frames[0]["path"]
    assert world.playing is False and world.playhead == 1.0
    assert reply["transport"]["stopped"] is True and reply["transport"]["playhead_restored"] is True
    commands = d["live"].commands()
    assert commands.index("set_song_time") < commands.index("start_playback")
    assert commands.count("start_playback") == 1 and commands.count("stop_playback") >= 1


def test_while_playing_frame_times_are_the_times_actually_taken_not_the_times_asked_for(tmp_path):
    world = PluginWorld(tempo=120.0)
    world.capture_seconds = 0.3        # slower than the 10 fps asked for
    reply, _ = playing_run(world, (0, 4, 10), tmp_path)
    assert reply["ok"] is True, reply
    frames = reply["frames"]
    requested = [f["requested_seconds"] for f in frames]
    actual = [f["seconds"] for f in frames]
    assert requested[:3] == pytest.approx([0.0, 0.1, 0.2])
    assert actual[1] - actual[0] >= 0.29 and actual != requested
    assert all("playhead_beat" in f for f in frames)
    assert reply["requested"]["fps"] == 10 and reply["achieved_fps"] < 10


def test_while_playing_stops_at_the_end_beat(tmp_path):
    world = PluginWorld(tempo=120.0)
    world.capture_seconds = 0.0
    reply, _ = playing_run(world, (0, 2, 4), tmp_path)
    assert reply["ok"] is True
    assert max(f["playhead_beat"] for f in reply["frames"]) <= 2.0 + 0.6
    assert world.playing is False


def test_while_playing_requires_the_transport_stopped_beforehand(tmp_path):
    world = PluginWorld()
    world.playing = True
    reply, d = playing_run(world, (0, 4, 2), tmp_path)
    assert reply["ok"] is False and "playing" in " ".join(reply["unsafe_reasons"])
    assert "start_playback" not in d["live"].commands() and d["capturer"].calls == []


def test_while_playing_puts_the_playhead_back_and_reads_the_transport_back_stopped(tmp_path):
    world = PluginWorld(playhead=12.5)
    world.capture_seconds = 0.0
    reply, d = playing_run(world, (0, 4, 2), tmp_path)
    assert world.playhead == 12.5 and world.playing is False
    last_reads = [c for c in d["live"].calls if c[0] == "get_arrangement_info"]
    assert last_reads
    assert reply["transport"] == {**reply["transport"], "stopped": True, "playing_after": False}


def test_while_playing_without_a_window_opening_still_stops_playback_on_failure(tmp_path):
    world = PluginWorld()
    world.open_fails = True
    reply, d = playing_run(world, (0, 4, 2), tmp_path)
    assert reply["ok"] is False and "start_playback" not in d["live"].commands()


def test_playback_stopped_on_failure_when_a_frame_cannot_be_captured(tmp_path):
    world = PluginWorld(playhead=3.0)
    world.capture_seconds = 0.0
    reply, d = playing_run(world, (0, 8, 2), tmp_path,
                           capturer=FakeCapturer(world, fail_on={3}))
    assert reply["ok"] is False
    assert world.playing is False and world.playhead == 3.0
    assert "stop_playback" in d["live"].commands()
    assert reply["transport"]["stopped"] is True
    assert "playback was stopped" in reply["error"] or "stopped playback" in reply["error"]
    assert len(reply["frames"]) == 2          # what was captured before the failure is reported


def test_playback_stopped_on_failure_when_a_frame_is_not_a_png(tmp_path):
    world = PluginWorld()
    world.capture_seconds = 0.0
    capturer = FakeCapturer(world)
    original = capturer.capture

    def bad_second(window_id, path):
        original(window_id, path)
        if len(capturer.calls) == 2:
            open(path, "wb").close()

    capturer.capture = bad_second
    reply, d = playing_run(world, (0, 8, 2), tmp_path, capturer=capturer)
    assert reply["ok"] is False and world.playing is False
    assert "stop_playback" in d["live"].commands()
    assert "PNG" in reply["error"]


def test_playback_stopped_on_failure_when_the_start_command_fails(tmp_path):
    world = PluginWorld()
    live = FakeLive(world, fail={"start_playback"})
    reply, d = playing_run(world, (0, 4, 2), tmp_path, live=live)
    assert reply["ok"] is False and world.playing is False
    assert "stop_playback" in live.commands()


def test_playback_stopped_on_failure_even_when_the_socket_stop_fails_the_stop_button_is_used(tmp_path):
    world = PluginWorld()
    world.capture_seconds = 0.0
    live = FakeLive(world, stop_fails=True)
    ui = FakePluginUI(world)
    original_stop = ui.op_stop_transport

    def stop():
        world.playing = False
        return original_stop()

    ui.op_stop_transport = stop
    reply, d = playing_run(world, (0, 4, 2), tmp_path, live=live, ui=ui,
                           capturer=FakeCapturer(world, fail_on={2}))
    assert reply["ok"] is False
    assert world.playing is False
    assert "stop_transport" in [c["op"] for c in ui.calls]
    assert reply["transport"]["stopped"] is True


def test_playback_stopped_on_failure_reports_plainly_when_it_cannot_be_stopped(tmp_path):
    world = PluginWorld()
    world.capture_seconds = 0.0
    live = FakeLive(world, stop_fails=True)
    ui = FakePluginUI(world, stop_fails=True)
    reply, _ = playing_run(world, (0, 4, 2), tmp_path, live=live, ui=ui,
                           capturer=FakeCapturer(world, fail_on={2}))
    assert reply["ok"] is False and reply["transport"]["stopped"] is False
    assert "STILL PLAYING" in reply["state_left"]


@pytest.mark.parametrize("spec", [
    (0, 4, pw.MAX_FPS + 1),
    (0, 4, 0),
    (0, 4, -1),
    (4, 4, 2),
    (8, 4, 2),
    (-1, 4, 2),
    (0, 4),
    (0, 4, 2, 9),
    ("a", 4, 2),
    (0, float("nan"), 2),
    (0, float("inf"), 2),
    (True, 4, 2),
    "0,4,2",
])
def test_caps_refuse_a_bad_while_playing_before_live_is_touched(tmp_path, spec):
    world = PluginWorld(tempo=120.0)
    reply, d = playing_run(world, spec, tmp_path)
    assert reply["ok"] is False
    assert d["driver"].calls == [] and d["live"].calls == [] and d["capturer"].calls == []


def test_caps_refuse_a_run_that_is_too_long_before_any_ui_or_playback(tmp_path):
    world = PluginWorld(tempo=120.0)
    reply, d = playing_run(world, (0, 100000, 1), tmp_path)
    assert reply["ok"] is False and "limit" in reply["error"]
    assert d["driver"].calls == [] and d["capturer"].calls == []
    assert not {"start_playback", "set_song_time"} & set(d["live"].commands())


def test_caps_allow_a_run_at_the_limits(tmp_path):
    world = PluginWorld(tempo=120.0)
    world.capture_seconds = 0.0
    reply, _ = playing_run(world, (0, 8, pw.MAX_FPS), tmp_path)
    assert reply["ok"] is True and len(reply["frames"]) <= pw.MAX_FRAMES


def test_caps_the_frame_count(tmp_path):
    world = PluginWorld(tempo=120.0)
    seconds = pw.MAX_FRAMES / pw.MAX_FPS + 5          # more frames than allowed at MAX_FPS
    assert seconds <= pw.MAX_SECONDS
    reply, d = playing_run(world, (0, seconds * 2, pw.MAX_FPS), tmp_path)
    assert reply["ok"] is False and "frames" in reply["error"]
    assert d["capturer"].calls == []


def test_caps_are_stated_constants():
    assert 0 < pw.MAX_FPS <= 10 and 0 < pw.MAX_FRAMES <= 100 and 0 < pw.MAX_SECONDS <= 60


def test_never_arms_or_records_and_only_the_playback_commands_are_sent(tmp_path):
    world = PluginWorld()
    world.capture_seconds = 0.0
    reply, d = playing_run(world, (0, 4, 2), tmp_path)
    allowed = {"get_track_info", "list_tracks", "get_arrangement_info", "get_session_info",
               "set_song_time", "start_playback", "stop_playback", "get_recording_status"}
    assert set(d["live"].commands()) <= allowed
    assert world.arm_calls == [] and world.recording is False


def test_never_arms_or_records_and_refuses_when_live_is_recording(tmp_path):
    world = PluginWorld()
    world.recording = True
    reply, d = playing_run(world, (0, 4, 2), tmp_path)
    assert reply["ok"] is False and "start_playback" not in d["live"].commands()
    assert "recording" in " ".join(reply["unsafe_reasons"])


def test_the_playback_commands_are_only_sent_when_while_playing_is_asked_for(tmp_path):
    world = PluginWorld()
    reply, d = run(world, 1, 1, tmp_path, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is True
    assert not {"start_playback", "stop_playback", "set_song_time"} & set(d["live"].commands())


# ── plain failures ──────────────────────────────────────────────


def test_a_lost_socket_is_reported_as_a_failure_reply_not_raised(tmp_path):
    world = PluginWorld()
    live = FakeLive(world, fail={"get_track_info"})
    reply, d = run(world, 1, 1, tmp_path, live=live, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False and "Not connected" in reply["error"]
    assert d["driver"].inputs() == []


def test_a_failed_step_after_opening_the_window_closes_it_again(tmp_path):
    world = PluginWorld()
    capturer = FakeCapturer(world, fail_on={1})
    reply, _ = run(world, 1, 1, tmp_path, capturer=capturer, output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False
    assert world.open_pairs() == []
    assert reply["window"]["open_after"] is False


def test_restored_on_failure_a_window_found_open_stays_open(tmp_path):
    world = PluginWorld()
    world.open_window(0, 0)
    reply, _ = run(world, 1, 1, tmp_path, capturer=FakeCapturer(world, fail_on={1}),
                   output_path=str(tmp_path / "a.png"), leave_open=False)
    assert reply["ok"] is False
    assert world.open_pairs() == [(0, 0)]          # a failed run changes nothing it found


def test_restored_on_failure_window_selection_and_frontmost_all_come_back(tmp_path):
    world = PluginWorld(selected=(2,))
    reply, _ = run(world, 1, 1, tmp_path, capturer=FakeCapturer(world, fail_on={1}),
                   output_path=str(tmp_path / "a.png"))
    assert reply["ok"] is False
    assert world.open_pairs() == [] and world.selected == [2] and world.front == TERMINAL
    assert reply["selection"]["restored"] and reply["frontmost"]["restored"]
