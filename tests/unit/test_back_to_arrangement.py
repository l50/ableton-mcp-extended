"""Unit tests for back_to_arrangement and per-track Session override reporting."""

import json
import os
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

if "MCP_Server.server" not in sys.modules:
    _mock_fastmcp = MagicMock()
    _mock_fastmcp.FastMCP.return_value.tool.return_value = lambda fn: fn
    sys.modules["mcp"] = MagicMock()
    sys.modules["mcp.server"] = MagicMock()
    sys.modules["mcp.server.fastmcp"] = _mock_fastmcp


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

from AbletonMCP_Remote_Script import AbletonMCP  # noqa: E402
from MCP_Server import connection, tools  # noqa: E402

CTX = MagicMock()


class _FakeParam:
    def __init__(self, value=0.85):
        self.value = value


class _FakeMixer:
    def __init__(self):
        self.volume = _FakeParam(0.85)
        self.panning = _FakeParam(0.0)


class _FakeArrangementClip:
    def __init__(self, name, start_time=0.0, end_time=16.0):
        self.name = name
        self.start_time = start_time
        self.end_time = end_time
        self.is_midi_clip = True
        self.is_audio_clip = False
        self.muted = False
        self.color = 0
        self.looping = False
        self.loop_start = 0.0
        self.loop_end = end_time - start_time
        self.start_marker = 0.0
        self.end_marker = end_time - start_time


class _FakeSessionClip:
    def __init__(self, name="Session Loop", length=4.0, is_playing=False):
        self.name = name
        self.length = length
        self.is_playing = is_playing
        self.is_recording = False


class _FakeClipSlot:
    def __init__(self, clip=None, track=None, slot_index=0, is_triggered=False):
        self.clip = clip
        self.has_clip = clip is not None
        self._track = track
        self._slot_index = slot_index
        self.is_triggered = is_triggered
        self.stop_calls = 0

    def fire(self):
        if not self.has_clip:
            raise RuntimeError("No clip in slot")
        self.clip.is_playing = True
        if self._track is not None:
            self._track.playing_slot_index = self._slot_index
            self._track._back_to_arranger = True
            if self._track._song is not None:
                self._track._song._back_to_arranger = True

    def stop(self):
        self.stop_calls += 1
        self.is_triggered = False
        if self.has_clip:
            self.clip.is_playing = False
        if self._track is not None and self._track.playing_slot_index == self._slot_index:
            self._track.playing_slot_index = -1


class _FakeTrack:
    def __init__(
        self,
        name,
        *,
        is_midi=True,
        arrangement_clips=(),
        session_clips=(),
        playing_slot_index=-1,
        back_to_arranger=False,
        reject_clear=False,
    ):
        self.name = name
        self.has_midi_input = is_midi
        self.has_audio_input = not is_midi
        self.is_foldable = False
        self.is_grouped = False
        self.group_track = None
        self.mute = False
        self.solo = False
        self.arm = False
        self.mixer_device = _FakeMixer()
        self.devices = []
        self.arrangement_clips = list(arrangement_clips)
        self.playing_slot_index = playing_slot_index
        self._back_to_arranger = back_to_arranger
        self.reject_clear = reject_clear
        self.bta_writes = []
        self._song = None
        self.stop_all_calls = []
        self.clip_slots = []
        for idx, clip in enumerate(session_clips):
            slot = _FakeClipSlot(clip=clip, track=self, slot_index=idx)
            self.clip_slots.append(slot)
            if clip is not None and clip.is_playing and self.playing_slot_index < 0:
                self.playing_slot_index = idx

    def _clear_session_playback(self):
        for slot in self.clip_slots:
            slot.is_triggered = False
            if slot.has_clip:
                slot.clip.is_playing = False
        self.playing_slot_index = -1

    def stop_all_clips(self, quantized=True):
        self.stop_all_calls.append(quantized)
        self._clear_session_playback()

    @property
    def back_to_arranger(self):
        return self._back_to_arranger

    @back_to_arranger.setter
    def back_to_arranger(self, value):
        self.bta_writes.append(value)
        if self.reject_clear and not value:
            return
        self._back_to_arranger = bool(value)
        if not value:
            self._clear_session_playback()
        if self._song is not None:
            self._song._sync_back_to_arranger()


class _FakeLive11Track(_FakeTrack):
    """Models a Live 11 Track, which has no per-track back_to_arranger attribute."""

    @property
    def back_to_arranger(self):
        raise AttributeError("'Track' object has no attribute 'back_to_arranger'")

    @back_to_arranger.setter
    def back_to_arranger(self, _value):
        raise AttributeError("'Track' object has no attribute 'back_to_arranger'")


class _FakeSong:
    """Models Ableton Live's LOM back_to_arranger semantics.

    Setting song.back_to_arranger = False stops Session playback and clears
    back_to_arranger on every track (including return and master tracks).
    Setting track.back_to_arranger = False returns only that track and updates
    song.back_to_arranger to whether any track, return track, or master track
    remains overridden.
    """

    def __init__(
        self,
        tracks=(),
        *,
        return_tracks=(),
        master_track=None,
        back_to_arranger=False,
        reject_clear=False,
    ):
        self.tracks = list(tracks)
        self.return_tracks = list(return_tracks)
        self.master_track = master_track if master_track is not None else _FakeTrack("Master")
        for track in (*self.tracks, *self.return_tracks, self.master_track):
            track._song = self
        self.is_playing = False
        self.tempo = 120.0
        self.signature_numerator = 4
        self.signature_denominator = 4
        self.current_song_time = 0.0
        self.song_length = 64.0
        self.loop = False
        self.loop_start = 0.0
        self.loop_length = 16.0
        self.arrangement_overdub = False
        self._back_to_arranger = back_to_arranger
        self.reject_clear = reject_clear
        self.bta_writes = []

    def _sync_back_to_arranger(self):
        all_tracks = (*self.tracks, *self.return_tracks, self.master_track)
        any_overridden = any(
            t._back_to_arranger or t.playing_slot_index >= 0 for t in all_tracks
        )
        if self.reject_clear and not any_overridden:
            return
        self._back_to_arranger = any_overridden

    @property
    def back_to_arranger(self):
        return self._back_to_arranger

    @back_to_arranger.setter
    def back_to_arranger(self, value):
        self.bta_writes.append(value)
        if self.reject_clear and not value:
            return
        self._back_to_arranger = bool(value)
        if not value:
            for track in (*self.tracks, *self.return_tracks, self.master_track):
                track._clear_session_playback()
                track._back_to_arranger = False


def _make_script(song):
    script = AbletonMCP.__new__(AbletonMCP)
    script._song = song
    script.log_message = MagicMock()
    script.schedule_message = MagicMock(side_effect=lambda _delay, fn: fn())
    return script


class _RemoteScriptBridge:
    """Connects MCP tools directly to AbletonMCP._process_command on a fake song."""

    def __init__(self, script):
        self.script = script

    def send_command(self, command_type, params=None):
        response = self.script._process_command({"type": command_type, "params": params or {}})
        if response.get("status") == "error":
            raise connection.LiveCommandError(response.get("message", "Unknown error"))
        return response.get("result", {})


# ── Remote Script: overridden_by_session flag ──────────────────────────


class TestRemoteOverriddenFlag:
    def test_track_without_playing_session_clip_is_not_overridden(self):
        track = _FakeTrack(
            "Guitar",
            arrangement_clips=[_FakeArrangementClip("Verse", 0.0, 16.0)],
            session_clips=[_FakeSessionClip("Idea", is_playing=False)],
        )
        script = _make_script(_FakeSong([track]))

        track_info = script._get_track_info(0)
        track_info_no_slots = script._get_track_info(0, include_clip_slots=False)
        arr_info = script._get_arrangement_info(-1)

        assert track_info["overridden_by_session"] is False
        assert track_info_no_slots["overridden_by_session"] is False
        assert arr_info["tracks"][0]["overridden_by_session"] is False

    def test_playing_session_clip_sets_flag_even_without_clip_slots(self):
        track = _FakeTrack(
            "Guitar",
            arrangement_clips=[_FakeArrangementClip("Verse", 0.0, 16.0)],
            session_clips=[_FakeSessionClip("Idea", is_playing=True)],
        )
        script = _make_script(_FakeSong([track], back_to_arranger=True))

        track_info = script._get_track_info(0)
        track_info_no_slots = script._get_track_info(0, include_clip_slots=False)
        arr_info = script._get_arrangement_info(-1)

        assert track_info["overridden_by_session"] is True
        assert track_info_no_slots["overridden_by_session"] is True
        assert arr_info["tracks"][0]["overridden_by_session"] is True

    def test_track_back_to_arranger_true_sets_flag_when_clip_not_playing(self):
        track = _FakeTrack(
            "Guitar",
            arrangement_clips=[_FakeArrangementClip("Verse", 0.0, 16.0)],
            session_clips=[_FakeSessionClip("Idea", is_playing=False)],
            back_to_arranger=True,
        )
        script = _make_script(_FakeSong([track], back_to_arranger=True))

        assert script._get_track_info(0)["overridden_by_session"] is True
        assert script._get_arrangement_info(0)["tracks"][0]["overridden_by_session"] is True

    def test_playing_slot_index_non_negative_sets_flag(self):
        track = _FakeTrack("Synth", playing_slot_index=2)
        script = _make_script(_FakeSong([track]))

        assert script._get_track_info(0)["overridden_by_session"] is True
        assert script._get_arrangement_info(0)["tracks"][0]["overridden_by_session"] is True

    def test_clip_is_playing_sets_flag_even_if_playing_slot_index_missing(self):
        track = _FakeTrack("Synth", session_clips=[_FakeSessionClip("Pad", is_playing=True)])
        del track.playing_slot_index
        script = _make_script(_FakeSong([track]))

        assert script._get_track_info(0)["overridden_by_session"] is True

    def test_magicmock_track_does_not_false_positive(self):
        script = _make_script(_FakeSong([]))
        assert script._track_overridden_by_session(MagicMock()) is False


# ── Remote Script: back_to_arrangement command ─────────────────────────


class TestRemoteBackToArrangement:
    def test_stops_all_playing_session_clips_and_clears_back_to_arranger(self):
        guitar = _FakeTrack(
            "Guitar",
            arrangement_clips=[_FakeArrangementClip("Verse")],
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        bass = _FakeTrack(
            "Bass",
            arrangement_clips=[_FakeArrangementClip("Bassline")],
            session_clips=[_FakeSessionClip("Bass Loop", is_playing=False)],
        )
        drums = _FakeTrack(
            "Drums",
            session_clips=[_FakeSessionClip("Beat", is_playing=True)],
            back_to_arranger=True,
        )
        song = _FakeSong([guitar, bass, drums], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command({"type": "back_to_arrangement", "params": {}})

        assert response == {
            "status": "success",
            "result": {
                "back_to_arranger": False,
                "stopped_tracks": [
                    {"index": 0, "name": "Guitar"},
                    {"index": 2, "name": "Drums"},
                ],
                "overridden_tracks": [],
            },
        }
        assert guitar.stop_all_calls == [False]
        assert bass.stop_all_calls == []
        assert drums.stop_all_calls == [False]
        assert song.bta_writes == [False]
        assert song.back_to_arranger is False

    def test_stops_only_specified_track_indices(self):
        guitar = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        drums = _FakeTrack(
            "Drums",
            session_clips=[_FakeSessionClip("Beat", is_playing=True)],
            back_to_arranger=True,
        )
        song = _FakeSong([guitar, drums], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command(
            {"type": "back_to_arrangement", "params": {"track_indices": [0, 0]}}
        )

        assert response["status"] == "success"
        result = response["result"]
        assert result["back_to_arranger"] is True
        assert result["stopped_tracks"] == [{"index": 0, "name": "Guitar"}]
        assert guitar.stop_all_calls == [False]
        assert guitar.bta_writes == [False]
        assert guitar.back_to_arranger is False
        assert guitar.clip_slots[0].clip.is_playing is False
        assert drums.stop_all_calls == []
        assert drums.bta_writes == []
        assert drums.back_to_arranger is True
        assert drums.clip_slots[0].clip.is_playing is True
        assert song.bta_writes == []
        assert song.back_to_arranger is True
        assert result["overridden_tracks"] == [{"index": 1, "name": "Drums"}]

    def test_specified_track_clears_song_bta_when_no_other_track_overridden(self):
        guitar = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        drums = _FakeTrack(
            "Drums",
            session_clips=[_FakeSessionClip("Beat", is_playing=False)],
            back_to_arranger=False,
        )
        song = _FakeSong([guitar, drums], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command(
            {"type": "back_to_arrangement", "params": {"track_indices": [0]}}
        )

        assert response == {
            "status": "success",
            "result": {
                "back_to_arranger": False,
                "stopped_tracks": [{"index": 0, "name": "Guitar"}],
                "overridden_tracks": [],
            },
        }
        assert guitar.bta_writes == [False]
        assert drums.bta_writes == []
        assert song.bta_writes == []
        assert song.back_to_arranger is False

    def test_per_track_refused_without_mutation_when_live_lacks_track_bta(self):
        guitar = _FakeLive11Track(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
        )
        drums = _FakeLive11Track(
            "Drums",
            session_clips=[_FakeSessionClip("Beat", is_playing=True)],
        )
        song = _FakeSong([guitar, drums], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command(
            {"type": "back_to_arrangement", "params": {"track_indices": [0, 1]}}
        )

        assert response["status"] == "error"
        assert "omit track_indices" in response["message"]
        assert guitar.stop_all_calls == []
        assert drums.stop_all_calls == []
        assert guitar.clip_slots[0].clip.is_playing is True
        assert drums.clip_slots[0].clip.is_playing is True
        assert song.bta_writes == []
        assert song.back_to_arranger is True

    def test_per_track_precheck_blocks_partial_mutation_across_multiple_tracks(self):
        guitar = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        drums = _FakeLive11Track(
            "Drums",
            session_clips=[_FakeSessionClip("Beat", is_playing=True)],
        )
        song = _FakeSong([guitar, drums], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command(
            {"type": "back_to_arrangement", "params": {"track_indices": [0, 1]}}
        )

        assert response["status"] == "error"
        assert "omit track_indices" in response["message"]
        assert guitar.stop_all_calls == []
        assert guitar.bta_writes == []
        assert guitar.back_to_arranger is True
        assert guitar.clip_slots[0].clip.is_playing is True
        assert drums.stop_all_calls == []
        assert drums.clip_slots[0].clip.is_playing is True
        assert song.bta_writes == []
        assert song.back_to_arranger is True

    def test_global_back_to_arrangement_succeeds_on_live_11_tracks(self):
        guitar = _FakeLive11Track(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
        )
        drums = _FakeLive11Track(
            "Drums",
            session_clips=[_FakeSessionClip("Beat", is_playing=True)],
        )
        song = _FakeSong([guitar, drums], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command({"type": "back_to_arrangement", "params": {}})

        assert response == {
            "status": "success",
            "result": {
                "back_to_arranger": False,
                "stopped_tracks": [
                    {"index": 0, "name": "Guitar"},
                    {"index": 1, "name": "Drums"},
                ],
                "overridden_tracks": [],
            },
        }
        assert guitar.stop_all_calls == [False]
        assert drums.stop_all_calls == [False]
        assert song.bta_writes == [False]
        assert song.back_to_arranger is False

    @pytest.mark.parametrize("bad_indices", [[-1], [2], [0, 2], [99]])
    def test_out_of_range_index_refused_before_changing_anything(self, bad_indices):
        guitar = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        bass = _FakeTrack("Bass")
        song = _FakeSong([guitar, bass], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command(
            {"type": "back_to_arrangement", "params": {"track_indices": bad_indices}}
        )

        assert response["status"] == "error"
        assert "out of range" in response["message"]
        assert "(1-2)" in response["message"]
        assert guitar.stop_all_calls == []
        assert guitar.clip_slots[0].clip.is_playing is True
        assert song.bta_writes == []
        assert song.back_to_arranger is True

    def test_empty_set_refuses_index_without_range_hint(self):
        song = _FakeSong([], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command(
            {"type": "back_to_arrangement", "params": {"track_indices": [0]}}
        )

        assert response["status"] == "error"
        assert "the Set has 0 track(s)" in response["message"]
        assert "(1-" not in response["message"]
        assert song.bta_writes == []

    @pytest.mark.parametrize(
        "bad_params,expected",
        [
            ("not-a-dict", "params must be an object"),
            ({"track_indices": "0"}, "list of track indices"),
            ({"track_indices": []}, "must not be empty"),
            ({"track_indices": [True]}, "integers"),
            ({"track_indices": [False]}, "integers"),
            ({"track_indices": ["0"]}, "integers"),
            ({"track_indices": [0.5]}, "integers"),
        ],
    )
    def test_invalid_params_refused_before_changing_anything(self, bad_params, expected):
        guitar = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        song = _FakeSong([guitar], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command({"type": "back_to_arrangement", "params": bad_params})

        assert response["status"] == "error"
        assert expected in response["message"]
        assert guitar.stop_all_calls == []
        assert song.bta_writes == []

    def test_fallback_to_zero_arg_stop_all_clips(self):
        track = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        calls = []

        def zero_arg_stop():
            calls.append("stopped")
            track.clip_slots[0].clip.is_playing = False
            track.playing_slot_index = -1

        track.stop_all_clips = zero_arg_stop
        song = _FakeSong([track], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command({"type": "back_to_arrangement", "params": {}})

        assert response["status"] == "success"
        assert calls == ["stopped"]
        assert response["result"]["stopped_tracks"] == [{"index": 0, "name": "Guitar"}]
        assert response["result"]["overridden_tracks"] == []

    def test_fallback_to_slot_stop_when_no_stop_all_clips(self):
        track = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        track.stop_all_clips = None
        song = _FakeSong([track], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command({"type": "back_to_arrangement", "params": {}})

        assert response["status"] == "success"
        assert track.clip_slots[0].stop_calls == 1
        assert track.clip_slots[0].clip.is_playing is False
        assert response["result"]["stopped_tracks"] == [{"index": 0, "name": "Guitar"}]

    def test_fallback_stops_playing_slot_index_when_active_slots_empty(self):
        track = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=False)],
            playing_slot_index=0,
            back_to_arranger=True,
        )
        track.stop_all_clips = None
        song = _FakeSong([track], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command({"type": "back_to_arrangement", "params": {}})

        assert response["status"] == "success"
        assert track.clip_slots[0].stop_calls == 1
        assert response["result"]["stopped_tracks"] == [{"index": 0, "name": "Guitar"}]

    def test_fallback_does_not_report_stopped_when_no_slot_stop_issued(self):
        track = _FakeTrack(
            "Guitar",
            session_clips=[],
            playing_slot_index=2,
            back_to_arranger=True,
        )
        track.stop_all_clips = None
        song = _FakeSong([track], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command({"type": "back_to_arrangement", "params": {}})

        assert response["status"] == "success"
        assert response["result"]["stopped_tracks"] == []

    def test_stops_triggered_queued_session_clip(self):
        track = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=False)],
        )
        track.clip_slots[0].is_triggered = True
        song = _FakeSong([track], back_to_arranger=True)
        script = _make_script(song)

        response = script._process_command({"type": "back_to_arrangement", "params": {}})

        assert response["status"] == "success"
        assert track.stop_all_calls == [False]
        assert response["result"]["stopped_tracks"] == [{"index": 0, "name": "Guitar"}]

    def test_reads_back_after_live_tick_commit(self):
        """Simulate Live committing song.back_to_arranger only on the next tick."""
        track = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        pending = {"bta": None}

        class _DeferredSong(_FakeSong):
            @property
            def back_to_arranger(self):
                return self._back_to_arranger

            @back_to_arranger.setter
            def back_to_arranger(self, value):
                self.bta_writes.append(value)
                pending["bta"] = bool(value)

        song = _DeferredSong([track], back_to_arranger=True)
        script = _make_script(song)

        def run_scheduled(delay, fn):
            if delay > 0 and pending["bta"] is not None:
                song._back_to_arranger = pending["bta"]
                if not song._back_to_arranger:
                    track.back_to_arranger = False
                pending["bta"] = None
            fn()

        script.schedule_message = MagicMock(side_effect=run_scheduled)

        response = script._process_command({"type": "back_to_arrangement", "params": {}})

        assert response["status"] == "success"
        assert response["result"]["back_to_arranger"] is False
        assert response["result"]["overridden_tracks"] == []

    def test_readback_error_is_logged_and_returned(self):
        class _BrokenReadbackSong(_FakeSong):
            @property
            def back_to_arranger(self):
                if self.bta_writes:
                    raise RuntimeError("readback failed")
                return True

            @back_to_arranger.setter
            def back_to_arranger(self, value):
                self.bta_writes.append(value)

        song = _BrokenReadbackSong([_FakeTrack("Guitar")])
        script = _make_script(song)

        response = script._process_command({"type": "back_to_arrangement", "params": {}})

        assert response["status"] == "error"
        assert "readback failed" in response["message"]
        script.log_message.assert_called()


# ── MCP tool layer + end-to-end with fake song ─────────────────────────


class TestBackToArrangementTool:
    @pytest.mark.parametrize(
        "bad_indices",
        [[], [0], [-1], [True], [False], ["1"], [1.5], 1, "1"],
    )
    def test_invalid_track_indices_rejected_before_socket(self, bad_indices):
        mock_ableton = MagicMock()
        with patch.object(connection, "get_ableton_connection", return_value=mock_ableton):
            out = tools.arrangement.back_to_arrangement(CTX, track_indices=bad_indices)
        assert out.startswith("Error returning to arrangement:")
        mock_ableton.send_command.assert_not_called()

    def test_end_to_end_acceptance_flow_with_fake_song(self):
        guitar = _FakeTrack(
            "Guitar",
            is_midi=False,
            arrangement_clips=[_FakeArrangementClip("Main Take", 0.0, 16.0)],
            session_clips=[_FakeSessionClip("Scratch Loop", is_playing=False)],
        )
        bass = _FakeTrack(
            "Bass",
            is_midi=True,
            arrangement_clips=[_FakeArrangementClip("Bass Line", 0.0, 16.0)],
            session_clips=[_FakeSessionClip("Bass Loop", is_playing=False)],
        )
        song = _FakeSong([guitar, bass])
        script = _make_script(song)
        bridge = _RemoteScriptBridge(script)

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            before_track = json.loads(tools.tracks.get_track_info(CTX, 1))
            before_arr = tools.arrangement.get_arrangement_info(CTX)

            assert before_track["overridden_by_session"] is False
            assert "[OVERRIDDEN BY SESSION]" not in before_arr
            assert "Back to Arrangement:" not in before_arr

            # Launch Session clip on Track 1 (Guitar).
            tools.clips.fire_clip(CTX, 1, 1)

            during_track = json.loads(tools.tracks.get_track_info(CTX, 1))
            during_track_no_slots = json.loads(
                tools.tracks.get_track_info(CTX, 1, include_clip_slots=False)
            )
            during_bass = json.loads(tools.tracks.get_track_info(CTX, 2))
            during_arr = tools.arrangement.get_arrangement_info(CTX)

            assert during_track["overridden_by_session"] is True
            assert during_track_no_slots["overridden_by_session"] is True
            assert during_bass["overridden_by_session"] is False
            assert "Back to Arrangement: active" in during_arr
            assert "Track 1: Guitar (Audio) — 1 clip(s) [OVERRIDDEN BY SESSION]" in during_arr
            assert "Track 2: Bass (MIDI) — 1 clip(s)\n" in during_arr

            # Return to Arrangement.
            reply = json.loads(tools.arrangement.back_to_arrangement(CTX))

            after_track = json.loads(tools.tracks.get_track_info(CTX, 1))
            after_arr = tools.arrangement.get_arrangement_info(CTX)

        assert reply == {
            "ok": True,
            "back_to_arranger": False,
            "stopped_tracks": [{"track_index": 1, "name": "Guitar"}],
            "overridden_tracks": [],
        }
        assert song.back_to_arranger is False
        assert after_track["overridden_by_session"] is False
        assert "[OVERRIDDEN BY SESSION]" not in after_arr
        assert "Back to Arrangement:" not in after_arr

    def test_end_to_end_specific_tracks_and_out_of_range_refusal(self):
        guitar = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        bass = _FakeTrack(
            "Bass",
            session_clips=[_FakeSessionClip("Bass Loop", is_playing=True)],
            back_to_arranger=True,
        )
        song = _FakeSong([guitar, bass], back_to_arranger=True)
        script = _make_script(song)
        bridge = _RemoteScriptBridge(script)

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            refused = tools.arrangement.back_to_arrangement(CTX, track_indices=[1, 99])
            assert "out of range" in refused
            assert guitar.clip_slots[0].clip.is_playing is True
            assert bass.clip_slots[0].clip.is_playing is True
            assert song.back_to_arranger is True

            reply = json.loads(tools.arrangement.back_to_arrangement(CTX, track_indices=[1]))

        assert reply == {
            "ok": True,
            "back_to_arranger": True,
            "stopped_tracks": [{"track_index": 1, "name": "Guitar"}],
            "overridden_tracks": [{"track_index": 2, "name": "Bass"}],
        }
        assert guitar.stop_all_calls == [False]
        assert guitar.bta_writes == [False]
        assert guitar.back_to_arranger is False
        assert bass.stop_all_calls == []
        assert bass.bta_writes == []
        assert bass.clip_slots[0].clip.is_playing is True
        assert bass.back_to_arranger is True
        assert song.bta_writes == []
        assert song.back_to_arranger is True

    def test_end_to_end_specific_track_flips_song_bta_false_when_last_overridden(self):
        guitar = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        bass = _FakeTrack(
            "Bass",
            session_clips=[_FakeSessionClip("Bass Loop", is_playing=False)],
            back_to_arranger=False,
        )
        song = _FakeSong([guitar, bass], back_to_arranger=True)
        script = _make_script(song)
        bridge = _RemoteScriptBridge(script)

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = json.loads(tools.arrangement.back_to_arrangement(CTX, track_indices=[1]))

        assert reply == {
            "ok": True,
            "back_to_arranger": False,
            "stopped_tracks": [{"track_index": 1, "name": "Guitar"}],
            "overridden_tracks": [],
        }
        assert song.bta_writes == []
        assert guitar.bta_writes == [False]
        assert song.back_to_arranger is False

    def test_reports_ok_false_when_live_leaves_targeted_track_overridden(self):
        guitar = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
            reject_clear=True,
        )
        bass = _FakeTrack(
            "Bass",
            session_clips=[_FakeSessionClip("Bass Loop", is_playing=True)],
            back_to_arranger=True,
        )
        song = _FakeSong([guitar, bass], back_to_arranger=True)
        script = _make_script(song)
        bridge = _RemoteScriptBridge(script)

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = json.loads(tools.arrangement.back_to_arrangement(CTX, track_indices=[1]))

        assert reply["ok"] is False
        assert reply["back_to_arranger"] is True
        assert reply["overridden_tracks"] == [
            {"track_index": 1, "name": "Guitar"},
            {"track_index": 2, "name": "Bass"},
        ]

    def test_targeted_call_reports_ok_true_when_return_track_keeps_song_bta_true(self):
        guitar = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        reverb_return = _FakeTrack("Reverb", back_to_arranger=True)
        song = _FakeSong(
            [guitar],
            return_tracks=[reverb_return],
            back_to_arranger=True,
        )
        script = _make_script(song)
        bridge = _RemoteScriptBridge(script)

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            targeted_reply = json.loads(
                tools.arrangement.back_to_arrangement(CTX, track_indices=[1])
            )
            global_reply = json.loads(tools.arrangement.back_to_arrangement(CTX))

        assert targeted_reply == {
            "ok": True,
            "back_to_arranger": True,
            "stopped_tracks": [{"track_index": 1, "name": "Guitar"}],
            "overridden_tracks": [],
        }
        assert guitar.bta_writes == [False]
        assert guitar.back_to_arranger is False
        assert global_reply == {
            "ok": True,
            "back_to_arranger": False,
            "stopped_tracks": [],
            "overridden_tracks": [],
        }
        assert reverb_return.back_to_arranger is False
        assert song.bta_writes == [False]

    def test_global_call_reports_ok_false_when_no_session_tracks_overridden_but_song_bta_stays_true(
        self,
    ):
        guitar = _FakeTrack("Guitar", back_to_arranger=False)
        master = _FakeTrack("Master", back_to_arranger=True)
        song = _FakeSong(
            [guitar],
            master_track=master,
            back_to_arranger=True,
            reject_clear=True,
        )
        script = _make_script(song)
        bridge = _RemoteScriptBridge(script)

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = json.loads(tools.arrangement.back_to_arrangement(CTX))

        assert reply["ok"] is False
        assert reply["back_to_arranger"] is True
        assert reply["overridden_tracks"] == []

    def test_reports_ok_false_when_live_leaves_back_to_arranger_true(self):
        guitar = _FakeTrack(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
            back_to_arranger=True,
        )
        song = _FakeSong([guitar], back_to_arranger=True, reject_clear=True)
        script = _make_script(song)
        bridge = _RemoteScriptBridge(script)

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = json.loads(tools.arrangement.back_to_arrangement(CTX))

        assert reply["ok"] is False
        assert reply["back_to_arranger"] is True
        assert reply["stopped_tracks"] == [{"track_index": 1, "name": "Guitar"}]
        assert reply["overridden_tracks"] == [{"track_index": 1, "name": "Guitar"}]

    def test_end_to_end_live_11_per_track_refused_without_mutation(self):
        guitar = _FakeLive11Track(
            "Guitar",
            session_clips=[_FakeSessionClip("Loop", is_playing=True)],
        )
        bass = _FakeLive11Track(
            "Bass",
            session_clips=[_FakeSessionClip("Bass Loop", is_playing=True)],
        )
        song = _FakeSong([guitar, bass], back_to_arranger=True)
        script = _make_script(song)
        bridge = _RemoteScriptBridge(script)

        with patch.object(connection, "get_ableton_connection", return_value=bridge):
            reply = tools.arrangement.back_to_arrangement(CTX, track_indices=[1, 2])

        assert reply.startswith("Error returning to arrangement:")
        assert "omit track_indices" in reply
        assert guitar.stop_all_calls == []
        assert bass.stop_all_calls == []
        assert guitar.clip_slots[0].clip.is_playing is True
        assert bass.clip_slots[0].clip.is_playing is True
        assert song.back_to_arranger is True
