"""Unit tests for the Remote Script's output-meter and CPU-load handlers.

Uses fake Song, Track and Application objects plus a virtual clock so stepped
sampling across scheduled Live ticks is tested deterministically with no sleep
and no running Live instance.
"""

import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest


class _StubControlSurface:
    def __init__(self, c_instance=None):
        pass

    def log_message(self, msg):
        pass


_framework = types.ModuleType("_Framework")
_cs_module = types.ModuleType("_Framework.ControlSurface")
_cs_module.ControlSurface = _StubControlSurface
sys.modules.setdefault("_Framework", _framework)
sys.modules.setdefault("_Framework.ControlSurface", _cs_module)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import AbletonMCP_Remote_Script as remote  # noqa: E402
from AbletonMCP_Remote_Script import AbletonMCP  # noqa: E402


class FakeTrack:
    """Fake Live track whose output_meter_* attributes advance per tick."""

    def __init__(
        self,
        name,
        *,
        is_audio=True,
        is_foldable=False,
        has_audio_output=True,
        samples=None,
    ):
        self.name = name
        self.has_audio_input = is_audio
        self.has_midi_input = not is_audio
        self.is_foldable = is_foldable
        self.has_audio_output = has_audio_output
        self._samples = list(samples or [(0.0, 0.0, 0.0)])
        self._tick = 0
        self.read_count = 0

    def advance(self):
        if self._tick + 1 < len(self._samples):
            self._tick += 1

    def _current(self, channel):
        if not self.has_audio_output:
            raise RuntimeError("output_meter is only valid for tracks with audio output")
        self.read_count += 1
        return self._samples[self._tick][channel]

    @property
    def output_meter_left(self):
        return self._current(0)

    @property
    def output_meter_right(self):
        return self._current(1)

    @property
    def output_meter_level(self):
        return self._current(2)


class FakeSong:
    def __init__(self, tracks=None, return_tracks=None, master_track=None, is_playing=False):
        self.tracks = list(tracks or [])
        self.return_tracks = list(return_tracks or [])
        self.master_track = master_track
        self.is_playing = is_playing


class FakeApplication:
    def __init__(self, average_process_usage=1.5, peak_process_usage=2.25):
        self.average_process_usage = average_process_usage
        self.peak_process_usage = peak_process_usage


def _make_script(
    tracks=None,
    return_tracks=None,
    master_track=None,
    *,
    is_playing=False,
    app=None,
    tick_seconds=0.1,
    run_scheduled=True,
):
    if tracks is None:
        tracks = [
            FakeTrack("Lead", samples=[(0.6, 0.5, 0.6), (0.8, 0.7, 0.8), (0.4, 0.3, 0.4)]),
            FakeTrack("Silent", samples=[(0.0, 0.0, 0.0)]),
            FakeTrack("Empty MIDI", is_audio=False, has_audio_output=False),
        ]
    if return_tracks is None:
        return_tracks = [FakeTrack("A-Reverb", samples=[(0.1, 0.1, 0.1), (0.2, 0.2, 0.2)])]
    if master_track is None:
        master_track = FakeTrack(
            "Main", samples=[(0.5, 0.4, 0.5), (0.7, 0.6, 0.7), (0.3, 0.2, 0.3)]
        )

    song = FakeSong(
        tracks=tracks,
        return_tracks=return_tracks,
        master_track=master_track,
        is_playing=is_playing,
    )
    script = AbletonMCP.__new__(AbletonMCP)
    script._song = song
    script.running = True
    script.log_message = MagicMock()
    script.application = MagicMock(
        return_value=app if app is not None else FakeApplication()
    )

    clock = [100.0]
    all_tracks = list(tracks) + list(return_tracks) + ([master_track] if master_track else [])

    def now():
        return clock[0]

    script._monotonic_time = now

    if run_scheduled:
        def schedule(delay, fn):
            if delay > 0:
                clock[0] += tick_seconds * delay
                for t in all_tracks:
                    t.advance()
            fn()

        script.schedule_message = MagicMock(side_effect=schedule)
    else:
        script.schedule_message = MagicMock()

    return script, clock


def _cmd(script, command_type, **params):
    return script._process_command({"type": command_type, "params": params})


class TestCommandClassification:
    def test_meters_and_cpu_are_not_main_thread_modifying_commands(self):
        assert "get_output_meters" not in remote.MAIN_THREAD_COMMANDS
        assert "get_cpu_load" not in remote.MAIN_THREAD_COMMANDS


class TestGetCpuLoad:
    def test_returns_average_and_peak_process_usage(self):
        app = FakeApplication(average_process_usage=3.25, peak_process_usage=5.5)
        script, _ = _make_script(app=app)

        reply = _cmd(script, "get_cpu_load")

        assert reply == {
            "status": "success",
            "result": {
                "average_process_usage": 3.25,
                "peak_process_usage": 5.5,
            },
        }
        script.schedule_message.assert_not_called()

    def test_reflects_load_increase_when_heavy_plugin_is_enabled(self):
        app = FakeApplication(average_process_usage=1.1, peak_process_usage=1.4)
        script, _ = _make_script(app=app)
        before = _cmd(script, "get_cpu_load")["result"]

        app.average_process_usage = 8.4
        app.peak_process_usage = 11.2
        after = _cmd(script, "get_cpu_load")["result"]

        assert after["average_process_usage"] > before["average_process_usage"]
        assert after["peak_process_usage"] > before["peak_process_usage"]

    def test_errors_when_application_is_unavailable(self):
        script, _ = _make_script()
        script.application = MagicMock(return_value=None)

        reply = _cmd(script, "get_cpu_load")

        assert reply["status"] == "error"
        assert "Live application" in reply["message"]

    def test_errors_when_application_lacks_process_usage_attributes(self):
        script, _ = _make_script(app=types.SimpleNamespace())

        reply = _cmd(script, "get_cpu_load")

        assert reply["status"] == "error"
        assert "process usage" in reply["message"]


class TestGetOutputMetersSampling:
    def test_samples_across_scheduled_ticks_and_computes_peak_and_average(self):
        script, _ = _make_script(is_playing=True, tick_seconds=0.125)

        with patch.object(remote.time, "sleep") as mock_sleep:
            reply = _cmd(script, "get_output_meters", duration_ms=250)

        mock_sleep.assert_not_called()
        assert reply["status"] == "success", reply
        res = reply["result"]
        # Tick 0 (t=0.0), tick 1 (t=0.125), tick 2 (t=0.25 >= deadline) -> 3 samples
        assert res["sample_count"] == 3
        assert res["duration_ms"] == 250.0
        assert res["elapsed_ms"] == 250.0
        assert res["is_playing"] is True
        # Scheduled tick 0 to enter main thread + 2 continuation ticks (delay=1)
        delays = [c.args[0] for c in script.schedule_message.call_args_list]
        assert delays == [0, 1, 1]

        lead, silent, empty_midi = res["tracks"]
        assert lead["index"] == 0
        assert lead["name"] == "Lead"
        assert lead["kind"] == "audio"
        assert lead["has_audio_output"] is True
        assert lead["peak"] == {"left": 0.8, "right": 0.7, "level": 0.8}
        assert lead["average"]["left"] == pytest.approx(0.6)
        assert lead["average"]["right"] == pytest.approx(0.5)
        assert lead["average"]["level"] == pytest.approx(0.6)

        assert silent["peak"] == {"left": 0.0, "right": 0.0, "level": 0.0}
        assert silent["average"] == {"left": 0.0, "right": 0.0, "level": 0.0}

        # Empty MIDI track never had its output_meter_* attributes read
        assert empty_midi["has_audio_output"] is False
        assert empty_midi["peak"] == {"left": 0.0, "right": 0.0, "level": 0.0}
        assert script._song.tracks[2].read_count == 0

        # Return track included when track_indices is omitted
        assert len(res["return_tracks"]) == 1
        ret = res["return_tracks"][0]
        assert ret["return_track"] == "A"
        assert ret["name"] == "A-Reverb"
        assert ret["peak"] == {"left": 0.2, "right": 0.2, "level": 0.2}
        assert ret["average"]["level"] == pytest.approx((0.1 + 0.2 + 0.2) / 3)

        # Main track always included
        assert res["main"]["name"] == "Main"
        assert res["main"]["peak"] == {"left": 0.7, "right": 0.6, "level": 0.7}
        assert res["main"]["average"]["level"] == pytest.approx(0.5)

    def test_filters_and_deduplicates_requested_track_indices(self):
        script, _ = _make_script(tick_seconds=0.1)

        reply = _cmd(script, "get_output_meters", track_indices=[1, 0, 1], duration_ms=100)

        assert reply["status"] == "success", reply
        res = reply["result"]
        assert [t["index"] for t in res["tracks"]] == [1, 0]
        assert res["return_tracks"] == []
        assert res["main"]["name"] == "Main"
        # Unrequested track 2 was never read; return track was never read
        assert script._song.return_tracks[0].read_count == 0

    def test_handles_missing_master_track(self):
        tracks = [FakeTrack("Only", samples=[(0.5, 0.5, 0.5)])]
        script, _ = _make_script(tracks=tracks, return_tracks=[], master_track=None)
        script._song.master_track = None

        reply = _cmd(script, "get_output_meters", duration_ms=50)

        assert reply["status"] == "success", reply
        assert reply["result"]["main"] is None

    def test_runs_directly_when_already_on_main_thread(self):
        script, clock = _make_script(tick_seconds=0.1)

        def schedule(delay, fn):
            if delay == 0:
                raise AssertionError("already on main thread")
            clock[0] += 0.1 * delay
            fn()

        script.schedule_message = MagicMock(side_effect=schedule)
        reply = _cmd(script, "get_output_meters", track_indices=[0], duration_ms=100)

        assert reply["status"] == "success", reply
        assert reply["result"]["sample_count"] == 2

    def test_respects_max_sample_cap_when_clock_does_not_advance(self):
        script, _ = _make_script(tick_seconds=0.0)
        with patch.object(remote, "METER_MAX_SAMPLES", 5):
            reply = _cmd(script, "get_output_meters", track_indices=[0], duration_ms=500)

        assert reply["status"] == "success", reply
        assert reply["result"]["sample_count"] == 5

    def test_monotonic_time_helper_returns_float(self):
        script = AbletonMCP.__new__(AbletonMCP)
        t = script._monotonic_time()
        assert isinstance(t, float)


class TestGetOutputMetersValidationAndErrors:
    @pytest.mark.parametrize(
        "params,expected",
        [
            ({"duration_ms": 0}, "duration_ms must be between"),
            ({"duration_ms": -50}, "duration_ms must be between"),
            ({"duration_ms": 5001}, "duration_ms must be between"),
            ({"duration_ms": True}, "duration_ms must be a number"),
            ({"duration_ms": "500"}, "duration_ms must be a number"),
            ({"duration_ms": float("nan")}, "finite"),
            ({"duration_ms": float("inf")}, "finite"),
            ({"track_indices": []}, "must not be empty"),
            ({"track_indices": "0"}, "must be a list"),
            ({"track_indices": 0}, "must be a list"),
            ({"track_indices": [True]}, "must be integers"),
            ({"track_indices": [1.5]}, "must be integers"),
            ({"track_indices": [-1]}, "must be >= 0"),
        ],
    )
    def test_invalid_params_rejected_before_scheduling_or_reading(self, params, expected):
        script, _ = _make_script()

        reply = _cmd(script, "get_output_meters", **params)

        assert reply["status"] == "error"
        assert expected in reply["message"]
        script.schedule_message.assert_not_called()
        assert all(t.read_count == 0 for t in script._song.tracks)
        assert script._song.master_track.read_count == 0

    def test_non_dict_params_rejected_before_scheduling(self):
        script, _ = _make_script()
        reply = script._process_command({"type": "get_output_meters", "params": ["bad"]})

        assert reply["status"] == "error"
        assert "params must be an object" in reply["message"]
        script.schedule_message.assert_not_called()

    def test_out_of_range_track_index_rejected_before_reading_any_meter(self):
        script, _ = _make_script()

        reply = _cmd(script, "get_output_meters", track_indices=[0, 99], duration_ms=500)

        assert reply["status"] == "error"
        assert "track_index 100 is out of range" in reply["message"]
        # Only the initial schedule_message(0, ...) ran; no ticks or meter reads happened
        assert script.schedule_message.call_count == 1
        assert all(t.read_count == 0 for t in script._song.tracks)
        assert script._song.master_track.read_count == 0

    def test_timeout_returns_error(self):
        script, _ = _make_script(run_scheduled=False)
        with patch.object(remote.queue.Queue, "get", side_effect=remote.queue.Empty):
            reply = _cmd(script, "get_output_meters", duration_ms=100)

        assert reply["status"] == "error"
        assert "Timeout" in reply["message"]

    def test_disconnect_mid_sampling_returns_error(self):
        script, clock = _make_script(tick_seconds=0.1)

        def schedule(delay, fn):
            if delay > 0:
                clock[0] += 0.1
                script.running = False
            fn()

        script.schedule_message = MagicMock(side_effect=schedule)
        reply = _cmd(script, "get_output_meters", track_indices=[0], duration_ms=500)

        assert reply["status"] == "error"
        assert "disconnected" in reply["message"]
