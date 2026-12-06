"""Unit tests for the Remote Script's arrangement audio clip warp marker handlers."""

import math
import os
import sys
import types
from unittest.mock import MagicMock

import pytest


class _StubControlSurface:
    def __init__(self, c_instance):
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


class FakeWarpMarker:
    """Matches Live.Clip.WarpMarker(sample_time, beat_time)."""

    def __init__(self, sample_time, beat_time):
        self.sample_time = float(sample_time)
        self.beat_time = float(beat_time)


_live_module = sys.modules.setdefault("Live", types.ModuleType("Live"))
_live_clip_module = sys.modules.setdefault("Live.Clip", types.ModuleType("Live.Clip"))
_live_clip_module.WarpMarker = FakeWarpMarker
_live_module.Clip = _live_clip_module


class FakeClip:
    """An arrangement clip whose warp markers commit on the next Live tick."""

    def __init__(
        self,
        name="Acme Guitar",
        *,
        is_audio=True,
        warping=True,
        warp_markers=None,
        dict_markers=False,
    ):
        self.name = name
        self.is_audio_clip = is_audio
        self.is_midi_clip = not is_audio
        self.warping = warping
        self.sample_rate = 48000.0
        self._dict_markers = dict_markers
        if warp_markers is None:
            initial = [(0.0, 0.0), (4.0, 2.0)]
        else:
            initial = list(warp_markers)
        self._committed = [(float(b), float(s)) for b, s in initial]
        self._pending = None
        self.calls = []
        self.ignore_add = False
        self.ignore_move = False
        self.ignore_remove = False
        self.override_added_sample_time = None
        self.override_moved_sample_time = None
        self.override_beat_to_sample_frames = None

    @property
    def warp_markers(self):
        if self._dict_markers:
            return [{"beat_time": b, "sample_time": s} for b, s in self._committed]
        return [FakeWarpMarker(s, b) for b, s in self._committed]

    def _current_markers(self):
        return list(self._pending if self._pending is not None else self._committed)

    def beat_to_sample_time(self, beat_time):
        """Match Live's Clip.beat_to_sample_time: returns sample frames."""
        if not self.warping:
            raise RuntimeError("Clip is not warped")
        if self.override_beat_to_sample_frames is not None:
            return self.override_beat_to_sample_frames
        points = sorted(self._current_markers(), key=lambda pair: pair[0])
        if len(points) < 2:
            b0, s0 = points[0]
            seconds = s0 + (beat_time - b0) * 0.5
        else:
            idx = 0
            while idx < len(points) - 2 and beat_time > points[idx + 1][0]:
                idx += 1
            (b0, s0), (b1, s1) = points[idx], points[idx + 1]
            seconds = s0 + (beat_time - b0) * (s1 - s0) / (b1 - b0)
        return seconds * self.sample_rate

    def add_warp_marker(self, warp_marker):
        if not isinstance(warp_marker, FakeWarpMarker):
            raise TypeError(
                "add_warp_marker requires Live.Clip.WarpMarker, got "
                + type(warp_marker).__name__
            )
        beat_time = float(warp_marker.beat_time)
        sample_time = float(warp_marker.sample_time)
        self.calls.append(("add_warp_marker", sample_time, beat_time))
        if self.ignore_add:
            return
        if self.override_added_sample_time is not None:
            sample_time = float(self.override_added_sample_time)
        markers = self._current_markers()
        markers.append((beat_time, sample_time))
        markers.sort(key=lambda pair: pair[0])
        self._pending = markers

    def move_warp_marker(self, beat_time, beat_time_distance):
        self.calls.append(("move_warp_marker", beat_time, beat_time_distance))
        if self.ignore_move:
            return
        markers = self._current_markers()
        for i, (b, s) in enumerate(markers):
            if abs(b - beat_time) <= 1e-6:
                new_sample = (
                    float(self.override_moved_sample_time)
                    if self.override_moved_sample_time is not None
                    else s
                )
                markers[i] = (b + beat_time_distance, new_sample)
                markers.sort(key=lambda pair: pair[0])
                self._pending = markers
                return
        raise RuntimeError(f"No marker at {beat_time}")

    def remove_warp_marker(self, beat_time):
        self.calls.append(("remove_warp_marker", beat_time))
        if self.ignore_remove:
            return
        markers = self._current_markers()
        remaining = [(b, s) for b, s in markers if abs(b - beat_time) > 1e-6]
        if len(remaining) == len(markers):
            raise RuntimeError(f"No marker at {beat_time}")
        self._pending = remaining

    def commit(self):
        if self._pending is not None:
            self._committed = self._pending
            self._pending = None


class FakeTrack:
    def __init__(self, name="Northwind Guitar", clips=()):
        self.name = name
        self.arrangement_clips = list(clips)


class FakeSong:
    def __init__(self, tracks=()):
        self.tracks = list(tracks)

    def commit(self):
        for track in self.tracks:
            for clip in track.arrangement_clips:
                clip.commit()


def _make_script(song):
    script = AbletonMCP.__new__(AbletonMCP)
    script._song = song
    script.log_message = MagicMock()
    script.show_message = MagicMock()

    def schedule(delay, fn):
        if delay >= 1:
            song.commit()
        fn()

    script.schedule_message = schedule
    return script


def _send(script, command_type, params):
    return script._process_command({"type": command_type, "params": params})


class TestGetClipWarpMarkers:
    def test_reads_sorted_warp_markers_from_objects(self):
        clip = FakeClip(warp_markers=[(4.0, 2.0), (0.0, 0.0), (2.0, 1.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(script, "get_clip_warp_markers", {"track_index": 0, "clip_index": 0})
        assert resp["status"] == "success"
        result = resp["result"]
        assert result["track_index"] == 0
        assert result["track_name"] == "Northwind Guitar"
        assert result["clip_index"] == 0
        assert result["clip_name"] == "Acme Guitar"
        assert result["warp_markers"] == [
            {"beat_time": 0.0, "sample_time": 0.0},
            {"beat_time": 2.0, "sample_time": 1.0},
            {"beat_time": 4.0, "sample_time": 2.0},
        ]

    def test_reads_dict_style_warp_markers(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)], dict_markers=True)
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(script, "get_clip_warp_markers", {"track_index": 0, "clip_index": 0})
        assert resp["status"] == "success"
        assert resp["result"]["warp_markers"] == [
            {"beat_time": 0.0, "sample_time": 0.0},
            {"beat_time": 4.0, "sample_time": 2.0},
        ]

    def test_refuses_unwarped_clip(self):
        clip = FakeClip(warping=False)
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(script, "get_clip_warp_markers", {"track_index": 0, "clip_index": 0})
        assert resp["status"] == "error"
        assert "not warped" in resp["message"]

    def test_refuses_midi_clip(self):
        clip = FakeClip(name="Synth Riff", is_audio=False, warping=False)
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(script, "get_clip_warp_markers", {"track_index": 0, "clip_index": 0})
        assert resp["status"] == "error"
        assert "not an audio clip" in resp["message"]

    @pytest.mark.parametrize(
        "tracks,params,expected",
        [
            ([], {"track_index": 0, "clip_index": 0}, "track_index 1 is out of range: the Set has 0"),
            ([FakeTrack()], {"track_index": 2, "clip_index": 0}, "track_index 3 is out of range: the Set has 1 track(s) (1-1)"),
            ([FakeTrack()], {"track_index": -1, "clip_index": 0}, "track_index 0 is out of range"),
            ([FakeTrack()], {"track_index": 0, "clip_index": 0}, "clip_index 1 is out of range: track 'Northwind Guitar' has 0"),
            ([FakeTrack(clips=[FakeClip()])], {"track_index": 0, "clip_index": 3}, "clip_index 4 is out of range: track 'Northwind Guitar' has 1 arrangement clip(s) (1-1)"),
            ([FakeTrack(clips=[FakeClip()])], {"track_index": True, "clip_index": 0}, "track_index must be an integer"),
            ([FakeTrack(clips=[FakeClip()])], {"track_index": 0, "clip_index": "0"}, "clip_index must be an integer"),
        ],
    )
    def test_refuses_bad_or_out_of_range_indices(self, tracks, params, expected):
        script = _make_script(FakeSong(tracks))
        resp = _send(script, "get_clip_warp_markers", params)
        assert resp["status"] == "error"
        assert expected in resp["message"]


class TestAddWarpMarker:
    def test_adds_marker_with_default_sample_time_and_reports_before_after(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "add_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "success"
        result = resp["result"]
        assert clip.calls == [("add_warp_marker", 1.0, 2.0)]
        assert result["added"] == {"beat_time": 2.0, "sample_time": 1.0}
        assert len(result["before"]) == 2
        assert result["after"] == [
            {"beat_time": 0.0, "sample_time": 0.0},
            {"beat_time": 2.0, "sample_time": 1.0},
            {"beat_time": 4.0, "sample_time": 2.0},
        ]

    def test_adds_marker_with_explicit_sample_time(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "add_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0, "sample_time": 1.15},
        )
        assert resp["status"] == "success"
        assert clip.calls == [("add_warp_marker", 1.15, 2.0)]
        assert resp["result"]["added"] == {"beat_time": 2.0, "sample_time": 1.15}

    def test_refuses_unwarped_clip_without_mutating(self):
        clip = FakeClip(warping=False)
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "add_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "error"
        assert "not warped" in resp["message"]
        assert clip.calls == []

    def test_refuses_duplicate_beat_time(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (2.0, 1.0), (4.0, 2.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "add_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "error"
        assert "already exists" in resp["message"]
        assert clip.calls == []

    @pytest.mark.parametrize(
        "params,expected",
        [
            ({"track_index": 0, "clip_index": 0, "beat_time": 2.0, "sample_time": -0.1}, "sample_time must be >= 0"),
            ({"track_index": 0, "clip_index": 0, "beat_time": 2.0, "sample_time": 0.0}, "must be greater than the previous"),
            ({"track_index": 0, "clip_index": 0, "beat_time": 2.0, "sample_time": 2.0}, "must be less than the next"),
            ({"track_index": 0, "clip_index": 0, "beat_time": float("nan")}, "beat_time must be a finite number"),
            ({"track_index": 0, "clip_index": 0, "beat_time": True}, "beat_time must be a finite number"),
            ({"track_index": 0, "clip_index": 0, "beat_time": "nope"}, "beat_time must be a finite number"),
            ({"track_index": 0, "clip_index": 0, "beat_time": 2.0, "sample_time": float("inf")}, "sample_time must be a finite number"),
        ],
    )
    def test_refuses_invalid_values_without_mutating(self, params, expected):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(script, "add_warp_marker", params)
        assert resp["status"] == "error"
        assert expected in resp["message"]
        assert clip.calls == []

    @pytest.mark.parametrize(
        "sample_rate",
        [0.0, -48000.0, float("nan"), float("inf"), float("-inf")],
    )
    def test_errors_when_clip_has_invalid_sample_rate(self, sample_rate):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)])
        clip.sample_rate = sample_rate
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "add_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "error"
        assert "invalid sample_rate" in resp["message"]
        assert clip.calls == []

    @pytest.mark.parametrize("sample_frames", [float("nan"), float("inf"), float("-inf")])
    def test_errors_when_beat_to_sample_time_returns_non_finite(self, sample_frames):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)])
        clip.override_beat_to_sample_frames = sample_frames
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "add_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "error"
        assert "non-finite" in resp["message"]
        assert clip.calls == []

    def test_errors_when_live_ignores_add(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)])
        clip.ignore_add = True
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "add_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "error"
        assert "Live did not add a warp marker" in resp["message"]

    def test_errors_when_live_places_wrong_sample_time(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)])
        clip.override_added_sample_time = 1.5
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "add_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0, "sample_time": 1.0},
        )
        assert resp["status"] == "error"
        assert "not requested" in resp["message"]

    def test_errors_when_live_clamps_derived_sample_time(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)])
        clip.override_added_sample_time = 1.5
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "add_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "error"
        assert "not requested" in resp["message"]


class TestMoveWarpMarker:
    def test_acceptance_workflow_pin_and_shift_middle_marker(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (8.0, 4.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))

        # Add transient marker at beat 2.0 and pin markers at 1.0 and 3.0.
        r1 = _send(script, "add_warp_marker", {"track_index": 0, "clip_index": 0, "beat_time": 2.0})
        r2 = _send(script, "add_warp_marker", {"track_index": 0, "clip_index": 0, "beat_time": 1.0})
        r3 = _send(script, "add_warp_marker", {"track_index": 0, "clip_index": 0, "beat_time": 3.0})
        assert all(r["status"] == "success" for r in (r1, r2, r3))
        transient_sample = r1["result"]["added"]["sample_time"]
        assert transient_sample == pytest.approx(1.0)

        # Move middle marker by -0.05 beat.
        move = _send(
            script,
            "move_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0, "beat_time_distance": -0.05},
        )
        assert move["status"] == "success"
        result = move["result"]
        assert result["moved"]["from_beat_time"] == pytest.approx(2.0)
        assert result["moved"]["to_beat_time"] == pytest.approx(1.95)
        assert result["moved"]["beat_time_distance"] == pytest.approx(-0.05)
        assert result["moved"]["sample_time"] == pytest.approx(transient_sample)

        # Read back and confirm pinned neighbours at 1.0 and 3.0 have not moved.
        read = _send(script, "get_clip_warp_markers", {"track_index": 0, "clip_index": 0})
        assert read["status"] == "success"
        markers = read["result"]["warp_markers"]
        assert markers == result["after"]
        assert markers[1] == {"beat_time": 1.0, "sample_time": 0.5}
        assert markers[2]["beat_time"] == pytest.approx(1.95)
        assert markers[2]["sample_time"] == pytest.approx(transient_sample)
        assert markers[3] == {"beat_time": 3.0, "sample_time": 1.5}

    def test_zero_distance_move_is_noop(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (2.0, 1.0), (4.0, 2.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "move_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0, "beat_time_distance": 0.0},
        )
        assert resp["status"] == "success"
        assert clip.calls == []
        assert resp["result"]["before"] == resp["result"]["after"]

    def test_matches_marker_within_tolerance_and_passes_exact_beat(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (2.00002, 1.0), (4.0, 2.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "move_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0, "beat_time_distance": 0.25},
        )
        assert resp["status"] == "success"
        assert clip.calls == [("move_warp_marker", 2.00002, 0.25)]
        assert resp["result"]["moved"]["to_beat_time"] == pytest.approx(2.25002)

    @pytest.mark.parametrize(
        "distance,expected",
        [
            (-1.0, "would cross or reach the previous warp marker at beat_time 1.0"),
            (-1.5, "would cross or reach the previous warp marker at beat_time 1.0"),
            (1.0, "would cross or reach the next warp marker at beat_time 3.0"),
            (2.0, "would cross or reach the next warp marker at beat_time 3.0"),
        ],
    )
    def test_refuses_move_crossing_or_reaching_neighbour(self, distance, expected):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (1.0, 0.5), (2.0, 1.0), (3.0, 1.5), (4.0, 2.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "move_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0, "beat_time_distance": distance},
        )
        assert resp["status"] == "error"
        assert expected in resp["message"]
        assert clip.calls == []

    def test_refuses_missing_marker(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "move_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 1.5, "beat_time_distance": 0.1},
        )
        assert resp["status"] == "error"
        assert "No warp marker found at beat_time 1.5" in resp["message"]
        assert "0, 4" in resp["message"]
        assert clip.calls == []

    def test_refuses_missing_marker_when_clip_has_no_markers(self):
        clip = FakeClip(warp_markers=[])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "move_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 1.5, "beat_time_distance": 0.1},
        )
        assert resp["status"] == "error"
        assert "existing beat_times: none" in resp["message"]

    def test_errors_when_live_ignores_move(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (2.0, 1.0), (4.0, 2.0)])
        clip.ignore_move = True
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "move_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0, "beat_time_distance": -0.05},
        )
        assert resp["status"] == "error"
        assert "Live did not move warp marker" in resp["message"]

    @pytest.mark.parametrize("distance", [0.99995, -0.99995, -5e-5, 5e-5])
    def test_errors_when_live_ignores_move_near_neighbour_or_sub_tolerance(self, distance):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (1.0, 0.5), (2.0, 1.0), (3.0, 1.5)])
        clip.ignore_move = True
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "move_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0, "beat_time_distance": distance},
        )
        assert resp["status"] == "error"
        assert "Live did not move warp marker" in resp["message"]

    def test_allows_sub_tolerance_move_when_live_applies_it(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (1.0, 0.5), (2.0, 1.0), (3.0, 1.5)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "move_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0, "beat_time_distance": -5e-5},
        )
        assert resp["status"] == "success"
        assert resp["result"]["moved"]["to_beat_time"] == pytest.approx(1.99995)
        assert resp["result"]["moved"]["sample_time"] == pytest.approx(1.0)

    def test_errors_when_live_shifts_sample_time_on_move(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (1.0, 0.5), (2.0, 1.0), (3.0, 1.5)])
        clip.override_moved_sample_time = 1.25
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "move_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0, "beat_time_distance": -0.05},
        )
        assert resp["status"] == "error"
        assert "sample_time shifted" in resp["message"]


class TestRemoveWarpMarker:
    def test_removes_marker_and_reports_before_after(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (2.0, 1.0), (4.0, 2.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "remove_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "success"
        result = resp["result"]
        assert clip.calls == [("remove_warp_marker", 2.0)]
        assert result["removed"] == {"beat_time": 2.0, "sample_time": 1.0}
        assert len(result["before"]) == 3
        assert result["after"] == [
            {"beat_time": 0.0, "sample_time": 0.0},
            {"beat_time": 4.0, "sample_time": 2.0},
        ]

    def test_refuses_nonexistent_marker_without_mutating(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (4.0, 2.0)])
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "remove_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.5},
        )
        assert resp["status"] == "error"
        assert "No warp marker found at beat_time 2.5" in resp["message"]
        assert clip.calls == []

    def test_refuses_unwarped_clip_without_mutating(self):
        clip = FakeClip(warping=False)
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "remove_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 0.0},
        )
        assert resp["status"] == "error"
        assert "not warped" in resp["message"]
        assert clip.calls == []

    def test_errors_when_live_ignores_remove(self):
        clip = FakeClip(warp_markers=[(0.0, 0.0), (2.0, 1.0), (4.0, 2.0)])
        clip.ignore_remove = True
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "remove_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "error"
        assert "Live did not remove warp marker" in resp["message"]

    def test_removes_marker_with_close_neighbour_within_tolerance(self):
        clip = FakeClip(
            warp_markers=[(0.0, 0.0), (2.0, 1.0), (2.00005, 1.000025), (4.0, 2.0)]
        )
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "remove_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "success"
        result = resp["result"]
        assert result["removed"] == {"beat_time": 2.0, "sample_time": 1.0}
        assert result["after"] == [
            {"beat_time": 0.0, "sample_time": 0.0},
            {"beat_time": 2.00005, "sample_time": 1.000025},
            {"beat_time": 4.0, "sample_time": 2.0},
        ]

    def test_errors_when_live_ignores_remove_with_close_neighbour(self):
        clip = FakeClip(
            warp_markers=[(0.0, 0.0), (2.0, 1.0), (2.00005, 1.000025), (4.0, 2.0)]
        )
        clip.ignore_remove = True
        script = _make_script(FakeSong([FakeTrack(clips=[clip])]))
        resp = _send(
            script,
            "remove_warp_marker",
            {"track_index": 0, "clip_index": 0, "beat_time": 2.0},
        )
        assert resp["status"] == "error"
        assert "Live did not remove warp marker" in resp["message"]
