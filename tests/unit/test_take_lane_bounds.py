"""Bounds edits against tick-delayed Live fakes; no socket or UI access."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.unit.test_remote_script_arrangement_edit import AbletonMCP, LiveClip, committing_schedule
from tests.unit.test_take_lanes import Lane


@pytest.fixture(params=["warped", "unwarped", "midi"])
def target(request):
    kind = request.param
    clip = LiveClip("Target", start_time=16., length=8., midi=kind == "midi",
                    warping=kind != "unwarped",
                    loop=(2., 6.) if kind == "unwarped" else (2., 10.))
    neighbour = LiveClip("Neighbour", start_time=24., length=4.)
    main, other_lane = LiveClip("Main"), LiveClip("Other lane")
    lane = Lane("Edit", [clip, neighbour])
    track = SimpleNamespace(name="Scratch", take_lanes=[lane, Lane("Keep", [other_lane])],
                            arrangement_clips=[main])
    script = AbletonMCP.__new__(AbletonMCP)
    script._song = SimpleNamespace(tracks=[track], return_tracks=[], tempo=120.,
                                   record_mode=False, is_playing=False)
    script.log_message = MagicMock()
    script.schedule_message = committing_schedule(clip, neighbour)
    return SimpleNamespace(script=script, clip=clip, neighbour=neighbour, lane=lane,
                           main=main, other_lane=other_lane, kind=kind)


def command(target, **changes):
    params = dict(track_index=0, lane_index=0, clip_index=0)
    params.update(changes)
    return target.script._process_command({"type": "set_take_lane_clip_bounds", "params": params})


@pytest.mark.parametrize("marker,delta", [("start_marker", 1.), ("start_marker", -1.),
                                        ("end_marker", -1.), ("end_marker", 1.)])
def test_narrow_and_widen_both_ends(target, marker, delta):
    if (delta > 0) == (marker == "end_marker"):
        target.neighbour.start_time = 41.
    before = {key: getattr(target.clip, key) for key in ("start_marker", "end_marker",
                                                       "loop_start", "loop_end")}
    bystanders = copy.deepcopy([c.__dict__ for c in (target.main, target.other_lane, target.neighbour)])
    value = before[marker] + delta
    result = command(target, **{marker: value})
    assert result["status"] == "success", result
    reply = result["result"]
    assert reply["previous"] == before
    assert reply["clip"] == target.script._list_take_lanes({"track_index": 0})["take_lanes"][0]["clips"][0]
    assert reply["clip"][marker] == value
    assert reply["clip"]["start"] == 16.
    # At 120 BPM one second of unwarped audio spans two song beats.
    expected_length = 8. + delta * (-1 if marker == "start_marker" else 1) * (
        2 if target.kind == "unwarped" else 1)
    assert reply["clip"]["end"] == 16. + expected_length
    assert not target.clip.looping
    assert [c.__dict__ for c in (target.main, target.other_lane, target.neighbour)] == bystanders


@pytest.mark.parametrize("changes", [{}, {"track_index": -1, "end_marker": 6.},
    {"track_index": 1, "end_marker": 6.}, {"track_index": True, "end_marker": 6.},
    {"lane_index": -1, "end_marker": 6.}, {"lane_index": 2, "end_marker": 6.},
    {"lane_index": 0.5, "end_marker": 6.}, {"clip_index": -1, "end_marker": 6.},
    {"clip_index": 2, "end_marker": 6.}, {"clip_index": True, "end_marker": 6.},
    {"start_marker": 7., "end_marker": 6.}, {"start_marker": 6., "end_marker": 6.},
    {"end_marker": float("inf")}, {"start_marker": float("nan")}, {"end_marker": True}])
def test_invalid_request_has_no_writes(target, changes):
    before = copy.deepcopy([c.__dict__ for c in target.lane.arrangement_clips])
    result = command(target, **changes)
    assert result["status"] == "error", result
    assert [c.__dict__ for c in target.lane.arrangement_clips] == before


def test_negative_start_only_allowed_for_midi(target):
    target.neighbour.start_time = 27.
    reply = command(target, start_marker=-1.)
    assert reply["status"] == ("success" if target.kind == "midi" else "error"), reply


def test_recording_refused_before_writes(target):
    target.script._song.record_mode = target.script._song.is_playing = True
    before = copy.deepcopy(target.clip.__dict__)
    result = command(target, start_marker=3.)
    assert result["status"] == "error"
    assert "recording" in result["message"]
    assert target.clip.__dict__ == before


def test_playing_is_allowed(target):
    target.script._song.is_playing = True
    assert command(target, start_marker=3.)["status"] == "success"


def test_overlapping_window_refused_in_song_beats(target):
    target.neighbour.start_time = 25.
    before = copy.deepcopy([c.__dict__ for c in target.lane.arrangement_clips])
    # Unwarped: 5 seconds = 10 beats, whose right edge at 26 hits the neighbour.
    result = command(target, end_marker=7. if target.kind == "unwarped" else 12.)
    assert result["status"] == "error", result
    assert "overlap" in result["message"]
    assert [c.__dict__ for c in target.lane.arrangement_clips] == before


def record_right_edges(target):
    """Collect the clip's right edge after every Live tick."""
    edges, schedule = [], target.script.schedule_message

    def tick(delay, step):
        def observed():
            edges.append(target.clip.end_time)
            step()
        schedule(delay, observed)

    target.script.schedule_message = tick
    return edges


def markers(target, start, end):
    """A window given in beats from the source start, in the clip's own units."""
    units = 0.5 if target.kind == "unwarped" else 1.
    return {"start_marker": 2. + (start - 2.) * units, "end_marker": 2. + (end - 2.) * units}


@pytest.mark.parametrize("old,new", [((2., 10.), (4., 12.)), ((4., 12.), (2., 10.)),
                                     ((2., 10.), (9., 15.))])
def test_sliding_to_an_overlapping_window_never_passes_the_old_right_edge(target, old, new):
    placed = markers(target, *old)
    target.clip.end_marker = target.clip.loop_end = placed["end_marker"]
    target.clip.start_marker = target.clip.loop_start = placed["start_marker"]
    target.clip.commit()
    edges = record_right_edges(target)
    window = markers(target, *new)
    result = command(target, **window)
    assert result["status"] == "success", result
    assert {key: result["result"]["clip"][key] for key in window} == window
    assert result["result"]["clip"]["end"] == 16. + new[1] - new[0]
    assert max(edges) <= 24.


def test_failed_slide_rolls_back_without_passing_the_old_right_edge(target):
    edges = record_right_edges(target)
    before = copy.deepcopy(target.clip.__dict__)
    snapshot, reads = target.script._clip_snapshot, []

    def misread_once(clip):
        snap = snapshot(clip)
        if clip is target.clip:
            reads.append(clip)
            if len(reads) == 2:
                snap["name"] = "Changed"
        return snap

    target.script._clip_snapshot = misread_once
    result = command(target, **markers(target, 4., 12.))
    assert result["status"] == "error", result
    assert "old markers and loop range restored" in result["message"]
    assert target.clip.__dict__ == before
    assert max(edges) <= 24.


def test_disjoint_window_refused_when_the_temporary_span_reaches_the_neighbour(target):
    before = copy.deepcopy([c.__dict__ for c in target.lane.arrangement_clips])
    result = command(target, **markers(target, 12., 20.))
    assert result["status"] == "error", result
    assert "two or more overlapping steps" in result["message"]
    assert "lane of its own" in result["message"]
    assert [c.__dict__ for c in target.lane.arrangement_clips] == before
    for step in ((7., 15.), (12., 20.)):
        assert command(target, **markers(target, *step))["status"] == "success"
    assert target.clip.end_time == 24.


def test_disjoint_window_is_allowed_with_room(target):
    target.neighbour.start_time = 200.
    window = markers(target, 12., 20.)
    result = command(target, **window)
    assert result["status"] == "success", result
    assert {key: result["result"]["clip"][key] for key in window} == window
    assert result["result"]["clip"]["end"] == 24.


def test_touching_neighbour_is_allowed(target):
    # One added second of unwarped audio spans 16.65 beats at Live's fastest tempo, 999 BPM.
    target.neighbour.start_time = 40.65 if target.kind == "unwarped" else 26.
    assert command(target, end_marker=7. if target.kind == "unwarped" else 12.)["status"] == "success"


@pytest.mark.parametrize("marker,delta", [("start_marker", 1.), ("end_marker", -1.)])
def test_narrowing_at_the_song_end_is_allowed(target, marker, delta):
    target.clip.start_time = 1576800. - 8.
    target.lane.arrangement_clips.remove(target.neighbour)
    result = command(target, **{marker: getattr(target.clip, marker) + delta})
    assert result["status"] == "success", result


@pytest.mark.parametrize("target", ["unwarped"], indirect=True)
def test_playhead_tempo_does_not_control_clip_length_readback(target):
    # Clip sits at 120 BPM (four seconds span eight beats), while the
    # playhead is in a 60 BPM section. Five seconds must read back as ten
    # beats at this clip, independently of the playhead's tempo.
    target.script._song.tempo = 60.
    target.neighbour.start_time = 41.
    result = command(target, end_marker=7.)
    assert result["status"] == "success", result
    assert result["result"]["clip"]["end"] == 26.
    assert result["result"]["clip"]["start"] == 16.


@pytest.mark.parametrize("target", ["unwarped"], indirect=True)
def test_unwarped_overlap_reserves_fastest_tempo_despite_slow_playhead(target):
    target.script._song.tempo = 60.
    # Neither 60 BPM at the playhead nor 120 BPM over the present window
    # predicts a collision at beat 40. But tempo automation may play the
    # added second at 999 BPM, extending the right edge to beat 40.65.
    target.neighbour.start_time = 40.
    before = copy.deepcopy([c.__dict__ for c in target.lane.arrangement_clips])
    result = command(target, end_marker=7.)
    assert result["status"] == "error", result
    assert "overlap" in result["message"]
    assert [c.__dict__ for c in target.lane.arrangement_clips] == before


@pytest.mark.parametrize("target", ["unwarped"], indirect=True)
def test_unwarped_length_can_follow_tempo_automation_over_new_window(target):
    # Change the observed right edge without changing the marker read-back.
    # A different per-instance seconds-to-beats ratio models the new tempo
    # map's integral while the shared fake keeps fixed marker semantics.
    class TempoMappedClip(LiveClip):
        @property
        def end_time(self):
            if self._committed["end_marker"] == 7.:
                return 28.
            return super().end_time

    target.clip.__class__ = TempoMappedClip
    target.neighbour.start_time = 41.
    result = command(target, end_marker=7.)
    assert result["status"] == "success", result
    assert result["result"]["clip"]["end"] == 28.


def test_looped_clip_keeps_loop_range_and_length(target):
    target.clip.looping = True
    target.clip.commit()
    before = (target.clip.loop_start, target.clip.loop_end, target.clip.end_time)
    assert command(target, start_marker=1., end_marker=12.)["status"] == "success"
    assert target.clip.looping
    assert (target.clip.loop_start, target.clip.loop_end, target.clip.end_time) == before


@pytest.mark.parametrize("failure", ["marker", "exception", "neighbour", "left", "removed"])
def test_failed_readback_or_setter_rolls_back(target, failure):
    original = target.script._apply_windows
    calls = []
    before = copy.deepcopy(target.clip.__dict__)

    def fail_once(windows):
        calls.append(True)
        yield from original(windows)
        if len(calls) == 1:
            if failure == "marker":
                target.clip.start_marker = 2.5
                target.clip.commit()
            elif failure == "exception":
                raise RuntimeError("setter refused")
            elif failure == "neighbour":
                target.neighbour.name = "Changed"
            elif failure == "left":
                target.clip.start_time = 17.
            else:
                target.lane.arrangement_clips.pop()

    target.script._apply_windows = fail_once
    result = command(target, start_marker=3.)
    assert result["status"] == "error", result
    assert len(calls) == 2  # Old window is applied on every failure path.
    if failure == "left":
        assert "restoring the old window also failed" in result["message"]
    else:
        assert "old markers and loop range restored" in result["message"]
        assert target.clip.__dict__ == before


def test_tool_translates_request_and_reply_indices(monkeypatch):
    from MCP_Server import connection
    from MCP_Server.tools import take_lanes
    conn = MagicMock()
    conn.send_command.return_value = {"track_index": 1, "lane_index": 2,
        "clip": {"clip_index": 3, "start_marker": 2.}, "previous": {"start_marker": 1.}}
    monkeypatch.setattr(connection, "get_ableton_connection", lambda: conn)
    result = json.loads(take_lanes.set_take_lane_clip_bounds(None, 2, 3, 4, end_marker=8.))
    conn.send_command.assert_called_once_with("set_take_lane_clip_bounds", {
        "track_index": 1, "lane_index": 2, "clip_index": 3, "end_marker": 8.})
    assert result == {"track_index": 2, "lane_index": 3, "clip": {"clip_index": 4,
        "start_marker": 2.}, "previous": {"start_marker": 1.}}


@pytest.mark.parametrize("changes", [{}, {"track_index": 0}, {"lane_index": True},
    {"clip_index": 0}, {"start_marker": float("nan")}, {"end_marker": True},
    {"start_marker": 8., "end_marker": 8.}])
def test_tool_invalid_inputs_never_connect(monkeypatch, changes):
    from MCP_Server import connection
    from MCP_Server.tools import take_lanes
    connect = MagicMock()
    monkeypatch.setattr(connection, "get_ableton_connection", connect)
    params = dict(track_index=1, lane_index=1, clip_index=1, end_marker=8.) if changes else dict(
        track_index=1, lane_index=1, clip_index=1)
    params.update(changes)
    assert take_lanes.set_take_lane_clip_bounds(None, **params).startswith("Error ")
    connect.assert_not_called()
