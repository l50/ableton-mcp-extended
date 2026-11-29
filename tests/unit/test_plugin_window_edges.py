"""capture_device_window: the less common failures (unreadable Live, odd answers from accessibility)."""

import os

import pytest

from MCP_Server import live_plugin_window as pw
from tests.unit.plugin_window_fakes import FakeLive, FakePluginUI, PluginWorld, deps


def run(world, tmp_path, ui=None, live=None, **kw):
    d = deps(world, ui=ui, live=live, tmp_dir=tmp_path)
    kw.setdefault("output_path", str(tmp_path / "a.png"))
    return pw.capture_device_window(0, 0, **kw, **d), d


def test_edges_an_output_path_that_is_a_folder_is_refused(tmp_path):
    reply, _ = run(PluginWorld(), tmp_path, output_path=str(tmp_path))
    assert reply["ok"] is False


@pytest.mark.parametrize("kwargs", [{"leave_open": "yes"}, {"overwrite": 1}])
def test_edges_leave_open_and_overwrite_must_be_booleans(tmp_path, kwargs):
    reply, d = run(PluginWorld(), tmp_path, **kwargs)
    assert reply["ok"] is False and d["driver"].calls == []


def test_edges_an_accessibility_op_that_fails_is_a_clear_error_and_the_state_is_restored(tmp_path):
    world = PluginWorld(selected=(2,))
    ui = FakePluginUI(world)
    ui.op_pw_windows = lambda: {"ok": False, "error": "Live's window list could not be read"}
    reply, _ = run(world, tmp_path, ui=ui)
    assert reply["ok"] is False and "window list could not be read" in reply["error"]
    assert world.selected == [2]


def test_edges_an_unreadable_tempo_refuses_while_playing(tmp_path):
    world = PluginWorld()
    live = FakeLive(world)
    live.send_command_original = live.send_command
    live.send_command = lambda n, p=None: {"tempo": 0} if n == "get_session_info" else live.send_command_original(n, p)
    reply, _ = run(world, tmp_path, live=live, while_playing=[0, 4, 2])
    assert reply["ok"] is False and "tempo" in reply["error"]


def test_edges_a_selection_title_that_disagrees_with_the_track_list_is_refused(tmp_path):
    world = PluginWorld()
    ui = FakePluginUI(world)
    ui.op_arrangement_editor = lambda: {"ok": True, "name": "Timeline, 1, selected on Nope, Track 1 of 3"}
    reply, d = run(world, tmp_path, ui=ui)
    assert reply["ok"] is False and "cannot be read reliably" in reply["error"]
    assert ui.inputs() == []


def test_edges_a_selection_that_never_reads_back_as_the_track_is_an_error(tmp_path):
    world = PluginWorld(selected=(1,))
    world.select_fails = True
    reply, _ = run(world, tmp_path)
    assert reply["ok"] is False and "could not select track 0" in reply["error"]


def test_edges_a_window_button_whose_state_cannot_be_read_is_an_error(tmp_path):
    world = PluginWorld()
    ui = FakePluginUI(world)
    ui.op_pw_device_button = lambda device_index, device_name: {"ok": True, "found": True, "state": None}
    reply, _ = run(world, tmp_path, ui=ui)
    assert reply["ok"] is False and "whether the device's plug-in window is open" in reply["error"]


def test_edges_a_window_that_goes_away_before_it_is_captured_is_an_error(tmp_path):
    world = PluginWorld()
    ui = FakePluginUI(world)
    original = ui.op_pw_windows
    calls = {"n": 0}

    def vanishing():
        calls["n"] += 1
        reply = original()
        if calls["n"] > 3:
            reply["cg"] = [w for w in reply["cg"] if w["id"] == 12]
        return reply

    ui.op_pw_windows = vanishing
    reply, d = run(world, tmp_path, ui=ui)
    assert reply["ok"] is False and "went away" in reply["error"]
    assert d["capturer"].calls == []


def test_edges_a_frame_file_that_already_exists_stops_the_sequence_before_playback(tmp_path):
    world = PluginWorld()
    (tmp_path / "a-0001.png").write_bytes(b"keep")
    reply, d = run(world, tmp_path, while_playing=[0, 2, 2])
    assert reply["ok"] is False and "already exists" in reply["error"]
    assert "start_playback" not in d["live"].commands()
    assert (tmp_path / "a-0001.png").read_bytes() == b"keep"


def test_edges_a_playhead_that_will_not_move_to_the_start_stops_the_run(tmp_path):
    world = PluginWorld()
    live = FakeLive(world)
    original = live.send_command
    live.send_command = lambda n, p=None: ({"time": 99.0} if n == "set_song_time" and p["time"] != 0.0
                                           else original(n, p))
    reply, d = run(world, tmp_path, live=live, while_playing=[4, 6, 2])
    assert reply["ok"] is False and "did not move the playhead" in reply["error"]
    assert "start_playback" not in d["live"].commands()


def test_edges_the_transport_reads_that_fail_after_stopping_are_reported(tmp_path):
    world = PluginWorld()
    world.capture_seconds = 0.0
    live = FakeLive(world)
    original = live.send_command
    state = {"stopped": False}

    def flaky(name, params=None):
        if name == "stop_playback":
            state["stopped"] = True
        if state["stopped"] and name == "get_arrangement_info":
            raise ConnectionError("lost")
        return original(name, params)

    live.send_command = flaky
    reply, _ = run(world, tmp_path, live=live, while_playing=[0, 2, 2])
    assert reply["ok"] is False and "could not read the transport after stopping" in reply["error"]


def test_edges_a_stop_command_that_raises_is_reported_and_the_stop_button_is_tried(tmp_path):
    world = PluginWorld()
    world.capture_seconds = 0.0
    live = FakeLive(world, fail={"stop_playback"})
    ui = FakePluginUI(world)
    original = ui.op_stop_transport
    ui.op_stop_transport = lambda: (setattr(world, "playing", False), original())[1]
    reply, _ = run(world, tmp_path, live=live, ui=ui, while_playing=[0, 2, 2])
    assert reply["ok"] is False and "stop_playback failed" in reply["error"]
    assert reply["transport"]["stopped"] is True and world.playing is False


def test_edges_a_playhead_that_cannot_be_put_back_is_reported(tmp_path):
    world = PluginWorld(playhead=12.0)
    world.capture_seconds = 0.0
    live = FakeLive(world)
    original = live.send_command
    live.send_command = lambda n, p=None: (
        {"time": 0.0} if n == "set_song_time" and p["time"] == 12.0 else original(n, p))
    reply, _ = run(world, tmp_path, live=live, while_playing=[0, 2, 2])
    assert reply["ok"] is False and reply["transport"]["playhead_restored"] is False


def test_edges_a_playhead_restore_that_raises_is_reported(tmp_path):
    world = PluginWorld(playhead=12.0)
    world.capture_seconds = 0.0
    live = FakeLive(world)
    original = live.send_command

    def boom(name, params=None):
        if name == "set_song_time" and params["time"] == 12.0:
            raise ConnectionError("lost")
        return original(name, params)

    live.send_command = boom
    reply, _ = run(world, tmp_path, live=live, while_playing=[0, 2, 2])
    assert reply["ok"] is False and "could not put the playhead back" in reply["error"]


def test_edges_a_window_that_cannot_be_read_back_at_the_end_is_reported(tmp_path):
    world = PluginWorld()
    ui = FakePluginUI(world)
    original = ui.op_pw_device_button
    calls = {"n": 0}

    def flaky(device_index, device_name):
        calls["n"] += 1
        if calls["n"] > 1:
            raise OSError("accessibility went away")
        return original(device_index, device_name)

    ui.op_pw_device_button = flaky
    reply, _ = run(world, tmp_path, ui=ui)
    assert reply["ok"] is False and "could not read or restore the plug-in window" in reply["error"]


def test_edges_the_frontmost_application_that_cannot_be_read_is_reported(tmp_path):
    world = PluginWorld()
    ui = FakePluginUI(world)
    original = ui.op_pw_env
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] > 1:
            raise OSError("gone")
        return original()

    ui.op_pw_env = flaky
    reply, _ = run(world, tmp_path, ui=ui)
    assert reply["ok"] is False and "frontmost application" in reply["error"]


def test_edges_a_transport_that_cannot_be_read_afterwards_is_reported(tmp_path):
    world = PluginWorld()
    ui = FakePluginUI(world)
    original = ui.op_ui_state
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] > 1:
            raise OSError("gone")
        return original()

    ui.op_ui_state = flaky
    reply, _ = run(world, tmp_path, ui=ui)
    assert reply["ok"] is False and "could not read the transport afterwards" in reply["error"]


def test_edges_the_default_live_connection_is_used_when_none_is_given(monkeypatch):
    from MCP_Server import connection

    class Boom:
        def send_command(self, *a, **k):
            raise ConnectionError("no live")

    monkeypatch.setattr(connection, "get_ableton_connection", lambda: Boom())
    reply = pw.capture_device_window(0, 0)
    assert reply["ok"] is False and "no live" in reply["error"]


def test_edges_a_file_that_appears_while_capturing_is_not_overwritten(tmp_path):
    world = PluginWorld()
    d = deps(world, tmp_dir=tmp_path)
    out = tmp_path / "a.png"
    original = d["capturer"].capture

    def capture_then_collide(window_id, path):
        original(window_id, path)
        out.write_bytes(b"someone else")

    d["capturer"].capture = capture_then_collide
    reply = pw.capture_device_window(0, 0, output_path=str(out), **d)
    assert reply["ok"] is False and "appeared meanwhile" in reply["error"]
    assert out.read_bytes() == b"someone else"
    assert not [n for n in os.listdir(tmp_path) if n.endswith(".part.png")]
