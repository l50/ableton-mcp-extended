"""The Remote Script's automation reads (get_automation_parameter, sample_automation) on fakes.

A parameter here follows an envelope of the playhead, and a playhead move
takes effect only when the main-thread tick ends (as in Live), so the stepped
sample_automation must yield before it reads each value.
"""

import sys
import types
from unittest.mock import MagicMock

import pytest

_framework = types.ModuleType("_Framework.ControlSurface")
_framework.ControlSurface = type("ControlSurface", (), {})
sys.modules.setdefault("_Framework", types.ModuleType("_Framework"))
sys.modules.setdefault("_Framework.ControlSurface", _framework)
_mock_mcp = MagicMock()
_mock_mcp.FastMCP.return_value.tool.return_value = lambda fn: fn
sys.modules.setdefault("mcp", MagicMock())
sys.modules.setdefault("mcp.server", MagicMock())
sys.modules.setdefault("mcp.server.fastmcp", _mock_mcp)

import AbletonMCP_Remote_Script as remote  # noqa: E402
from AbletonMCP_Remote_Script import AbletonMCP  # noqa: E402


class Song:
    def __init__(self):
        self._time = 0.0          # what Live has applied
        self._pending = None      # set this tick, applied when the tick ends
        self.is_playing = False
        self.tracks = []
        self.return_tracks = []
        self.master_track = None

    @property
    def current_song_time(self):
        return self._time

    @current_song_time.setter
    def current_song_time(self, value):
        self._pending = float(value)

    def end_tick(self):
        if self._pending is not None:
            self._time, self._pending = self._pending, None


class Param:
    def __init__(self, song, name, lo, hi, envelope, unit="", state=1):
        self.song = song
        self.name = name
        self.min = lo
        self.max = hi
        self.envelope = envelope
        self.unit = unit
        self.automation_state = state
        self.is_quantized = False

    @property
    def value(self):
        return self.envelope(self.song.current_song_time)

    def str_for_value(self, v):
        return f"{v:.2f}{self.unit}"


def ns(**kw):
    return types.SimpleNamespace(**kw)


@pytest.fixture
def script():
    song = Song()
    vol = Param(song, "Track Volume", 0.0, 1.0, lambda t: min(1.0, t / 10.0), " dB")
    pan = Param(song, "Track Panning", -1.0, 1.0, lambda t: 0.0)
    send = Param(song, "A-Reverb", 0.0, 1.0, lambda t: 0.5)
    freq = Param(song, "Frequency", 0.0, 1.0, lambda t: 0.25)
    res = Param(song, "Resonance", 0.0, 1.0, lambda t: 0.75)
    dup = [Param(song, "Dup", 0.0, 1.0, lambda t: 0.0), Param(song, "Dup", 0.0, 1.0, lambda t: 0.0)]
    tempo = Param(song, "Song Tempo", 20.0, 999.0, lambda t: 120.0 if t < 16 else 90.0)
    filt = ns(name="Auto Filter", parameters=[freq, res] + dup)
    track = ns(name="Drums", devices=[filt, ns(name="Auto Filter 2", parameters=[])],
               mixer_device=ns(volume=vol, panning=pan, sends=[send]))
    twin = ns(name="Twin", devices=[ns(name="Same", parameters=[]), ns(name="Same", parameters=[])],
              mixer_device=ns(volume=vol, panning=pan, sends=[]))
    song.tracks = [track, twin]
    song.master_track = ns(name="Main", devices=[],
                           mixer_device=ns(volume=vol, panning=pan, sends=[], song_tempo=tempo))
    song.view = types.SimpleNamespace(selected_track=track)
    obj = AbletonMCP.__new__(AbletonMCP)
    obj._song = song
    obj.log_message = MagicMock()

    def schedule(_delay, fn):
        song.end_tick()
        fn()

    obj.schedule_message = MagicMock(side_effect=schedule)
    return obj


def command(script, name, **params):
    return script._process_command({"type": name, "params": params})


def test_sample_automation_is_a_main_thread_command():
    assert "sample_automation" in remote.MAIN_THREAD_COMMANDS
    assert "get_automation_parameter" not in remote.MAIN_THREAD_COMMANDS


def test_get_automation_parameter_formats_values_through_live(script):
    script._song._time = 5.0
    reply = command(script, "get_automation_parameter", track_index=0, mixer="volume",
                    values=[0.0, 1.0])
    assert reply["status"] == "success", reply
    r = reply["result"]
    assert r["track"] == "Drums" and r["device"] == "Mixer" and r["parameter"] == "Track Volume"
    assert r["value"] == 0.5 and r["display"] == "0.50 dB"
    assert r["formatted"] == [[0.0, "0.00 dB"], [1.0, "1.00 dB"]]
    assert r["automation_state"] == 1 and r["playhead"] == 5.0 and r["playing"] is False


@pytest.mark.parametrize(
    "params,name",
    [
        ({"song_tempo": True}, "Song Tempo"),
        ({"main": True, "mixer": "volume"}, "Track Volume"),
        ({"track_name": "drums", "mixer": "panning"}, "Track Panning"),
        ({"track_index": 0, "mixer": "send", "send_index": 0}, "A-Reverb"),
        ({"track_index": 0, "device_index": 0, "parameter_name": "frequency"}, "Frequency"),
        ({"track_index": 0, "device_name": "auto filter", "parameter_index": 1}, "Resonance"),
    ],
)
def test_get_automation_parameter_targets(script, params, name):
    reply = command(script, "get_automation_parameter", **params)
    assert reply["status"] == "success", reply
    assert reply["result"]["parameter"] == name


@pytest.mark.parametrize(
    "params,message",
    [
        ({"track_index": 0, "mixer": "fader"}, "mixer must be"),
        ({"track_index": 0, "mixer": "send", "send_index": 3}, "send_index 3 is out of range"),
        ({"track_index": 0}, "Give mixer, device_index or device_name"),
        ({"track_index": 0, "device_index": 5, "parameter_name": "x"}, "device_index 5"),
        ({"track_index": 0, "device_name": "EQ", "parameter_name": "x"}, "no device named 'EQ'"),
        ({"track_index": 1, "device_name": "same", "parameter_name": "x"}, "2 devices named"),
        ({"track_index": 0, "device_index": 0, "parameter_name": "Drive"}, "no parameter named"),
        ({"track_index": 0, "device_index": 0, "parameter_name": "dup"}, "2 parameters named"),
        ({"track_index": 0, "device_index": 0, "parameter_index": 9}, "parameter_index 9"),
        ({"track_index": 7, "mixer": "volume"}, "out of range"),
        ({"track_index": 0, "mixer": "volume", "values": [0.0] * 513}, "At most 512"),
    ],
)
def test_get_automation_parameter_refuses(script, params, message):
    reply = command(script, "get_automation_parameter", **params)
    assert reply["status"] == "error"
    assert message in reply["message"]


def test_sample_automation_reads_after_each_tick_and_restores_the_playhead(script):
    script._song._time = 3.0
    reply = command(script, "sample_automation", track_index=0, mixer="volume",
                    beats=[2, 8, 20])
    assert reply["status"] == "success", reply
    r = reply["result"]
    assert [(s["beat"], s["value"], s["playhead"]) for s in r["samples"]] == [
        (2.0, 0.2, 2.0), (8.0, 0.8, 8.0), (20.0, 1.0, 20.0)]
    assert r["samples"][1]["display"] == "0.80 dB"
    assert r["playhead_before"] == 3.0 and r["playhead_after"] == 3.0
    assert r["playing"] is False


def test_sample_automation_settle_ticks(script):
    reply = command(script, "sample_automation", song_tempo=True, beats=[15.5, 16.0],
                    settle_ticks=3)
    assert [s["value"] for s in reply["result"]["samples"]] == [120.0, 90.0]
    # 3 ticks per beat plus one to put the playhead back
    assert script.schedule_message.call_count == 3 * 2 + 1 + 1


@pytest.mark.parametrize(
    "params,message",
    [
        ({"beats": []}, "at least one beat"),
        ({"beats": [-1]}, ">= 0"),
        ({"beats": list(range(33))}, "At most 32"),
    ],
)
def test_sample_automation_refuses_bad_beats(script, params, message):
    reply = command(script, "sample_automation", track_index=0, mixer="volume", **params)
    assert reply["status"] == "error" and message in reply["message"]


def test_sample_automation_refuses_while_playing(script):
    script._song.is_playing = True
    reply = command(script, "sample_automation", track_index=0, mixer="volume", beats=[1])
    assert reply["status"] == "error" and "playing" in reply["message"]
    assert script._song._pending is None and script._song._time == 0.0


def test_sample_automation_puts_the_playhead_back_when_a_read_fails(script):
    script._song._time = 7.0
    param = script._song.tracks[0].mixer_device.volume
    calls = {"n": 0}

    def flaky(t):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("parameter went away")
        return 0.5

    param.envelope = flaky
    reply = command(script, "sample_automation", track_index=0, mixer="volume", beats=[1, 2, 3])
    assert reply["status"] == "error" and "parameter went away" in reply["message"]
    script._song.end_tick()
    assert script._song.current_song_time == 7.0


def test_select_track_reports_the_previous_selection(script):
    song = script._song
    song.view = types.SimpleNamespace(selected_track=song.tracks[1])
    song.return_tracks = [types.SimpleNamespace(name="A-Reverb")]
    reply = command(script, "select_track", track_name="drums")
    assert reply["status"] == "success", reply
    assert reply["result"] == {"before": {"track_index": 1, "name": "Twin"}, "selected": "Drums"}
    assert song.view.selected_track is song.tracks[0]
    command(script, "select_track", return_track_index=0)
    reply = command(script, "get_automation_parameter", song_tempo=True)
    assert reply["result"]["selected_track"] == {"return_track_index": 0, "name": "A-Reverb"}
    command(script, "select_track", main=True)
    reply = command(script, "get_automation_parameter", song_tempo=True)
    assert reply["result"]["selected_track"] == {"main": True, "name": "Main"}
    assert "select_track" in remote.MAIN_THREAD_COMMANDS
