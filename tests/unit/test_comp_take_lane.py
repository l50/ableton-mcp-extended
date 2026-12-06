"""Comping a take-lane region onto the main lane, against stub Live objects.

The stubs are the arrangement-edit ones: clip loop and marker settings take
effect when the main-thread tick ends, and a duplicate landing on part of a
clip cuts that part out, as pasting does. A take lane holds clips the same
way; the comp must leave it exactly as it was. As measured on Live 12.4.16, a
clip made from a recorded file opens on the recording's last pass, and
Track.duplicate_clip_to_arrangement given a take-lane clip copies the
main-lane clips in that clip's span instead. Nothing here contacts Live.
"""
import json
import types
from unittest.mock import MagicMock

import pytest

# Imported first: it stubs Live's _Framework so the Remote Script can load.
from tests.unit.test_remote_script_arrangement_edit import (  # isort: skip
    LiveClip,
    LiveTrack,
    committing_schedule,
    drive,
    make_script,
    note,
)
from AbletonMCP_Remote_Script import MAIN_THREAD_COMMANDS  # noqa: E402  # isort: skip

RECORDING = "/Recorded/Loop Recording.wav"
LOOP_START, PASS = 8.0, 16.0
FILE_WARP_MARKERS = [(0.0, 0.0), (0.015625, 0.03125)]


def warp_markers(points=FILE_WARP_MARKERS):
    return [types.SimpleNamespace(sample_time=a, beat_time=b) for a, b in points]


def take(k, name=None):
    """Pass k (1-based) of a 3-pass warped loop recording over beats 8-24.

    As in Live, every pass plays the same recorded file: pass k occupies
    file beats 16(k-1) to 16k.
    """
    clip = LiveClip(name or "Take {0}".format(k), start_time=LOOP_START, length=PASS,
                    midi=False, loop=(PASS * (k - 1), PASS * k))
    clip.file_path = RECORDING
    clip.warp_markers = warp_markers()
    return clip


def audio(name, start, length, warping=True):
    clip = LiveClip(name, start_time=start, length=length, midi=False, warping=warping)
    clip.warp_markers = warp_markers()
    return clip


class StrictClip(LiveClip):
    """A clip made from a file, setting its window the way Live 12.4.16 does (measured).

    A new loop or marker value is checked against the values committed at the
    end of the last tick ("Cannot set LoopEnd before LoopStart"), and an
    unlooped clip's start marker follows its loop start.
    """

    _CHECKS = {"loop_start": ("loop_end", False), "loop_end": ("loop_start", True),
               "start_marker": ("end_marker", False), "end_marker": ("start_marker", True)}

    def __setattr__(self, name, value):
        if name in self._CHECKS and name not in self.__dict__.get("refuse", ()):
            other, is_end = self._CHECKS[name]
            committed = self._committed[other]
            if (value <= committed) if is_end else (value >= committed):
                raise RuntimeError("Cannot set {0} {1} {2}".format(
                    name, "before" if is_end else "after", other))
            if name == "loop_start" and not self._committed["looping"]:
                LiveClip.start_marker.fset(self, value)
        LiveClip.__setattr__(self, name, value)


class MidiCopy(LiveClip):
    def set_notes(self, notes):
        self.notes = [dict(pitch=p, start_time=t, duration=d, velocity=v, mute=m, note_id=i)
                      for i, (p, t, d, v, m) in enumerate(notes)]


class CompTrack(LiveTrack):
    """A track that makes clips the way Live 12.4 does.

    create_audio_clip makes an unlooped warped clip from the file that opens on
    the recording's last pass (file beats 32-48), with the file's warp markers,
    and sets its window as Live does (StrictClip).
    create_midi_clip makes an empty looped clip. duplicate_clip_to_arrangement
    given a take-lane clip copies the main-lane clips in that clip's span.
    on_create, if set, sees each new clip.
    """

    def __init__(self, name="Gtr", clips=()):
        super().__init__(name, clips=clips)
        self.take_lanes = []
        self.on_create = None
        self.create_audio_clip = MagicMock(side_effect=self._create_audio)
        self.create_midi_clip = MagicMock(side_effect=self._create_midi)

    def _add(self, clip):
        clip.warp_markers = warp_markers()
        if self.on_create:
            self.on_create(clip)
        self.arrangement_clips.append(clip)
        self._sort()

    def _create_audio(self, file_path, position):
        clip = StrictClip(file_path.rsplit("/", 1)[-1][:-4], start_time=position, length=16.0,
                          midi=False, loop=(32.0, 48.0))
        clip.file_path = file_path
        self._add(clip)

    def _create_midi(self, start_time, length):
        self._add(MidiCopy("MIDI Clip", start_time=start_time, length=length, looping=True))

    def _duplicate(self, clip, destination_time):
        lanes = [c for lane in self.take_lanes for c in lane.arrangement_clips]
        if any(clip is c for c in lanes):
            for main in [c for c in self.arrangement_clips
                         if c.start_time < clip.end_time and c.end_time > clip.start_time]:
                super()._duplicate(main, destination_time + main.start_time - clip.start_time)
            return
        super()._duplicate(clip, destination_time)


class Lane:
    def __init__(self, name, clips=()):
        self.name = name
        self.arrangement_clips = list(clips)


def recorded_track(main=None):
    """A track after a 3-pass loop recording, with older main-lane clips around the loop."""
    if main is None:
        main = [audio("Old A", 0.0, 12.0), audio("Old B", 12.0, 8.0), audio("Old C", 20.0, 12.0)]
    track = CompTrack("Gtr", clips=main)
    track.take_lanes = [Lane("Take {0}".format(k), [take(k)]) for k in (1, 2, 3)]
    return track


def lane_state(track):
    return [(lane.name, [(c.name, c.start_time, c.end_time, c.start_marker, c.end_marker,
                          c.loop_start, c.loop_end, c.file_path) for c in lane.arrangement_clips])
            for lane in track.take_lanes]


def main_state(track):
    return [(c.name, c.start_time, c.end_time, c.start_marker, c.end_marker, c.file_path)
            for c in track.arrangement_clips]


def comp(track, **params):
    script = make_script(song=types.SimpleNamespace(tracks=[track], return_tracks=[]))
    request = dict(track_index=0, lane_index=1, start_time=8.0, end_time=24.0)
    request.update(params)
    return script, drive(script._comp_take_lane_region(request), track)


def inside(track, low, high):
    return [c for c in track.arrangement_clips if c.start_time < high and c.end_time > low]


class TestWholeLoop:
    def test_comp_lane_2_leaves_exactly_its_take_on_the_main_lane(self):
        track = recorded_track()
        lanes = lane_state(track)
        _, result = comp(track)
        clips = inside(track, 8.0, 24.0)
        assert len(clips) == 1
        new, lane_clip = clips[0], track.take_lanes[1].arrangement_clips[0]
        assert (new.file_path, new.start_marker, new.end_marker) == \
            (lane_clip.file_path, lane_clip.start_marker, lane_clip.end_marker) == \
            (RECORDING, 16.0, 32.0)
        assert (new.start_time, new.end_time, new.warping) == (8.0, 24.0, True)
        assert lane_state(track) == lanes
        assert all(len(lane.arrangement_clips) == 1 for lane in track.take_lanes)

    def test_neighbours_are_trimmed_and_the_inside_clip_replaced(self):
        track = recorded_track()
        _, result = comp(track)
        assert main_state(track) == [
            ("Old A", 0.0, 8.0, 0.0, 8.0, "/Samples/Old A.wav"),
            ("Take 2", 8.0, 24.0, 16.0, 32.0, RECORDING),
            ("Old C", 24.0, 32.0, 4.0, 12.0, "/Samples/Old C.wav")]
        assert result["replaced"] == [{"name": "Old B", "start_time": 12.0, "end_time": 20.0}]
        assert result["trimmed"] == [
            {"name": "Old A", "start_time": 0.0, "end_time": 12.0,
             "kept": [{"start_time": 0.0, "end_time": 8.0}]},
            {"name": "Old C", "start_time": 20.0, "end_time": 32.0,
             "kept": [{"start_time": 24.0, "end_time": 32.0}]}]

    def test_reply_names_the_new_clip_and_its_source(self):
        track = recorded_track()
        _, result = comp(track)
        assert result["clips"] == [result["clip"]]
        clip = result["clip"]
        assert (clip["clip_index"], clip["start_time"], clip["end_time"]) == (1, 8.0, 24.0)
        assert (clip["start_marker"], clip["end_marker"], clip["file_path"]) == \
            (16.0, 32.0, RECORDING)
        assert clip["source"] == {"clip_index": 0, "name": "Take 2", "start_time": 8.0,
                                  "end_time": 24.0, "whole_clip": True}
        assert {k: result[k] for k in ("track_index", "track", "lane_index", "lane",
                                       "destination_start", "destination_end",
                                       "take_lanes_unchanged")} == {
            "track_index": 0, "track": "Gtr", "lane_index": 1, "lane": "Take 2",
            "destination_start": 8.0, "destination_end": 24.0, "take_lanes_unchanged": True}

    def test_nothing_staged_is_left_behind(self):
        track = recorded_track()
        comp(track)
        assert max(c.end_time for c in track.arrangement_clips) == 32.0
        assert len(track.arrangement_clips) == 3

    def test_comp_onto_an_empty_main_lane(self):
        track = recorded_track(main=[])
        _, result = comp(track, lane_index=0)
        assert main_state(track) == [("Take 1", 8.0, 24.0, 0.0, 16.0, RECORDING)]
        assert (result["replaced"], result["trimmed"]) == ([], [])

    def test_clip_spanning_the_whole_range_keeps_both_sides(self):
        track = recorded_track(main=[audio("Long", 0.0, 40.0)])
        _, result = comp(track)
        assert main_state(track) == [
            ("Long", 0.0, 8.0, 0.0, 8.0, "/Samples/Long.wav"),
            ("Take 2", 8.0, 24.0, 16.0, 32.0, RECORDING),
            ("Long", 24.0, 40.0, 24.0, 40.0, "/Samples/Long.wav")]
        assert result["trimmed"] == [{"name": "Long", "start_time": 0.0, "end_time": 40.0,
                                      "kept": [{"start_time": 0.0, "end_time": 8.0},
                                               {"start_time": 24.0, "end_time": 40.0}]}]


class TestSubRange:
    def test_only_the_range_is_replaced_and_both_sides_trimmed(self):
        track = recorded_track()
        comp(track, lane_index=1)
        lanes = lane_state(track)
        _, result = comp(track, lane_index=0, start_time=12.0, end_time=16.0)
        assert main_state(track) == [
            ("Old A", 0.0, 8.0, 0.0, 8.0, "/Samples/Old A.wav"),
            ("Take 2", 8.0, 12.0, 16.0, 20.0, RECORDING),
            ("Take 1", 12.0, 16.0, 4.0, 8.0, RECORDING),
            ("Take 2", 16.0, 24.0, 24.0, 32.0, RECORDING),
            ("Old C", 24.0, 32.0, 4.0, 12.0, "/Samples/Old C.wav")]
        assert result["replaced"] == []
        assert [t["kept"] for t in result["trimmed"]] == [
            [{"start_time": 8.0, "end_time": 12.0}, {"start_time": 16.0, "end_time": 24.0}]]
        assert result["clip"]["source"]["whole_clip"] is False
        assert lane_state(track) == lanes

    def test_shift_places_the_take_later(self):
        track = recorded_track(main=[audio("Bed", 32.0, 32.0)])
        _, result = comp(track, lane_index=2, start_time=16.0, end_time=24.0, shift_beats=32.0)
        assert main_state(track) == [
            ("Bed", 32.0, 48.0, 0.0, 16.0, "/Samples/Bed.wav"),
            ("Take 3", 48.0, 56.0, 40.0, 48.0, RECORDING),
            ("Bed", 56.0, 64.0, 24.0, 32.0, "/Samples/Bed.wav")]
        assert (result["destination_start"], result["destination_end"]) == (48.0, 56.0)

    def test_range_wider_than_the_lane_clears_the_main_lane_where_the_lane_is_empty(self):
        track = recorded_track(main=[audio("Long", 0.0, 40.0)])
        _, result = comp(track, start_time=4.0, end_time=28.0)
        assert main_state(track) == [
            ("Long", 0.0, 4.0, 0.0, 4.0, "/Samples/Long.wav"),
            ("Take 2", 8.0, 24.0, 16.0, 32.0, RECORDING),
            ("Long", 28.0, 40.0, 28.0, 40.0, "/Samples/Long.wav")]
        assert result["trimmed"][0]["kept"] == [{"start_time": 0.0, "end_time": 4.0},
                                                {"start_time": 28.0, "end_time": 40.0}]

    def test_gap_between_lane_clips_is_cleared(self):
        track = recorded_track(main=[audio("Long", 0.0, 40.0), audio("Mid", 40.0, 4.0)])
        first, second = take(1, "Early"), take(1, "Late")
        first.cut_right(12.0)
        second.cut_left(16.0)
        track.take_lanes[0].arrangement_clips = [first, second]
        _, result = comp(track, lane_index=0)
        assert main_state(track) == [
            ("Long", 0.0, 8.0, 0.0, 8.0, "/Samples/Long.wav"),
            ("Early", 8.0, 12.0, 0.0, 4.0, RECORDING),
            ("Late", 16.0, 24.0, 8.0, 16.0, RECORDING),
            ("Long", 24.0, 40.0, 24.0, 40.0, "/Samples/Long.wav"),
            ("Mid", 40.0, 44.0, 0.0, 4.0, "/Samples/Mid.wav")]
        assert [c["source"]["name"] for c in result["clips"]] == ["Early", "Late"]
        assert "clip" not in result

    def test_unwarped_take_is_narrowed_in_seconds(self):
        lane_clip = audio("Dry", 8.0, 16.0, warping=False)
        track = recorded_track(main=[])
        track.take_lanes[0].arrangement_clips = [lane_clip]
        comp(track, lane_index=0, start_time=12.0, end_time=20.0)
        (new,) = track.arrangement_clips
        assert (new.start_time, new.end_time, new.start_marker, new.end_marker) == \
            (12.0, 20.0, 2.0, 6.0)

    def test_midi_take_copies_the_notes_it_plays(self):
        riff = [note(36, 0.0), note(38, 4.5), note(43, 8.0), note(40, 15.0)]
        lane_clip = LiveClip("Keys", start_time=8.0, length=16.0, notes=riff)
        track = CompTrack("Keys", clips=[LiveClip("Old", 0.0, 32.0)])
        track.take_lanes = [Lane("Take", [lane_clip])]
        script, result = comp(track, lane_index=0, start_time=12.0, end_time=20.0)
        new = track.arrangement_clips[1]
        assert (new.name, new.start_time, new.end_time, new.loop_start, new.loop_end) == \
            ("Keys", 12.0, 20.0, 4.0, 12.0)
        assert [e[:2] for e in script._note_events(new)] == [(12.5, 38), (16.0, 43)]
        assert result["clip"]["is_midi"] is True

    def test_midi_notes_within_tolerance_of_piece_boundaries_match_half_open_window(self):
        whole_notes = [note(36, 0.0), note(40, 15.9995)]
        whole_clip = LiveClip("Whole", start_time=8.0, length=16.0, notes=whole_notes)
        track = CompTrack("Keys", clips=[])
        track.take_lanes = [Lane("Take", [whole_clip])]
        script, _ = comp(track, lane_index=0, start_time=8.0, end_time=24.0)
        assert [e[:2] for e in script._note_events(track.arrangement_clips[0])] == [
            (8.0, 36), (23.9995, 40)]

        sub_notes = [note(36, 3.9995), note(38, 4.0), note(43, 11.9995), note(45, 12.0)]
        sub_clip = LiveClip("Sub", start_time=8.0, length=16.0, notes=sub_notes)
        track2 = CompTrack("Keys", clips=[])
        track2.take_lanes = [Lane("Take", [sub_clip])]
        script2, _ = comp(track2, lane_index=0, start_time=12.0, end_time=20.0)
        assert [e[:2] for e in script2._note_events(track2.arrangement_clips[0])] == [
            (12.0, 38), (19.9995, 43)]


def record_window_calls(clip, calls):
    """Record the order in which a clip's loop range and markers are set."""
    original = type(clip)

    class Recording(original):
        def __setattr__(self, name, value):
            if name in ("loop_start", "loop_end", "start_marker", "end_marker"):
                calls.append(name)
            original.__setattr__(self, name, value)

    clip.__class__ = Recording


class TestRecordedFileTraps:
    def test_copy_opening_on_the_last_pass_is_put_on_the_takes_window(self):
        track = recorded_track(main=[audio("Old", 0.0, 32.0)])
        opened = []
        track.on_create = lambda clip: opened.append((clip.loop_start, clip.loop_end))
        comp(track, lane_index=0)
        new = inside(track, 8.0, 24.0)[0]
        assert opened == [(32.0, 48.0)]
        assert (new.start_marker, new.end_marker, new.loop_start, new.loop_end) == \
            (0.0, 16.0, 0.0, 16.0)

    def test_loop_range_is_set_before_the_markers(self):
        track = recorded_track(main=[])
        calls = []
        track.on_create = lambda clip: record_window_calls(clip, calls)
        comp(track, lane_index=0, start_time=12.0, end_time=16.0)
        (new,) = track.arrangement_clips
        assert (new.start_marker, new.end_marker) == (4.0, 8.0)
        assert calls == ["loop_start", "start_marker", "loop_end", "end_marker"]

    def test_window_after_the_opened_pass_widens_the_ends_first(self):
        track = recorded_track(main=[])
        track.take_lanes[0].arrangement_clips = [take(5)]
        calls = []
        track.on_create = lambda clip: record_window_calls(clip, calls)
        comp(track, lane_index=0)
        (new,) = track.arrangement_clips
        assert (new.loop_start, new.loop_end, new.start_marker, new.end_marker) == \
            (64.0, 80.0, 64.0, 80.0)
        assert calls == ["loop_end", "end_marker", "loop_start", "start_marker", "loop_end",
                         "end_marker"]

    def test_the_strict_clip_refuses_what_live_refuses(self):
        clip = StrictClip("Rec", start_time=0.0, length=16.0, midi=False, loop=(48.0, 54.0))
        clip.loop_start = 16.0
        with pytest.raises(RuntimeError, match="Cannot set loop_end before loop_start"):
            clip.loop_end = 32.0
        clip.commit()
        assert (clip.loop_start, clip.start_marker) == (16.0, 16.0)
        clip.loop_end = 32.0

    def test_take_lane_clips_are_never_duplicated(self):
        track = recorded_track()
        comp(track)
        lanes = [c for lane in track.take_lanes for c in lane.arrangement_clips]
        assert not [call for call in track.duplicate_clip_to_arrangement.call_args_list
                    if any(call.args[0] is c for c in lanes)]
        track.create_audio_clip.assert_called_once()
        assert track.create_audio_clip.call_args.args[0] == RECORDING

    def test_extra_clips_made_while_staging_are_removed(self):
        track = recorded_track()
        before = main_state(track)
        script = make_script(song=types.SimpleNamespace(tracks=[track], return_tracks=[]))
        real = script._stage_take

        def stage(track_, clip, at):
            copy = real(track_, clip, at)
            track_._duplicate(track_.arrangement_clips[0], at + 100.0)
            return copy

        script._stage_take = stage
        with pytest.raises(RuntimeError, match="made 1 clip.s. it was not asked for.*main lane "
                                               "was not changed"):
            drive(script._comp_take_lane_region(
                {"track_index": 0, "lane_index": 1, "start_time": 8.0, "end_time": 24.0}),
                track)
        assert main_state(track) == before

    def test_copy_with_other_warp_markers_is_refused(self):
        track = recorded_track()
        track.take_lanes[1].arrangement_clips[0].warp_markers = warp_markers(
            [(0.0, 0.0), (1.0, 2.5)])
        before = main_state(track)
        with pytest.raises(RuntimeError, match="warp markers differ.*main lane was not changed"):
            comp(track)
        assert main_state(track) == before


class TestRefusals:
    @pytest.mark.parametrize("params,message", [
        ({"track_index": 3}, "out of range"),
        ({"lane_index": 3}, "Take lane 4 does not exist: track 'Gtr' has 3"),
        ({"lane_index": -1}, "Take lane 0 does not exist"),
        ({"lane_index": True}, "Take lane True does not exist"),
        ({"lane_index": None}, "Take lane None does not exist"),
        ({"start_time": 16.0, "end_time": 16.0}, "empty or inverted"),
        ({"start_time": 20.0, "end_time": 12.0}, "empty or inverted"),
        ({"start_time": -4.0}, "before the start of the song"),
        ({"start_time": 30.0, "end_time": 40.0}, "Take lane 2 \\('Take 2'\\) has no clip between beats 30.0"),
        ({"start_time": 0.0, "end_time": 8.0}, "has no clip"),
        ({"start_time": "8"}, "start_time must be a number"),
        ({"end_time": float("nan")}, "end_time must be a number"),
        ({"shift_beats": True}, "shift_beats must be a number"),
        ({"shift_beats": -20.0}, "outside Live's range"),
    ])
    def test_refused_before_anything_changes(self, params, message):
        track = recorded_track()
        before, lanes = main_state(track), lane_state(track)
        with pytest.raises((ValueError, IndexError), match=message):
            comp(track, **params)
        assert main_state(track) == before
        assert lane_state(track) == lanes
        track.duplicate_clip_to_arrangement.assert_not_called()
        track.delete_clip.assert_not_called()

    def test_part_of_a_looped_take_is_refused(self):
        track = recorded_track()
        track.take_lanes[1].arrangement_clips[0]._committed.update(looping=True, loop_end=20.0)
        with pytest.raises(ValueError, match="is looped"):
            comp(track, start_time=12.0, end_time=16.0)
        track.duplicate_clip_to_arrangement.assert_not_called()

    def test_comp_while_recording_is_refused(self):
        track = recorded_track()
        before = main_state(track)
        script = make_script(song=types.SimpleNamespace(tracks=[track], return_tracks=[],
                                                        record_mode=True, is_playing=True))
        with pytest.raises(RuntimeError, match="recording in the Arrangement"):
            drive(script._comp_take_lane_region(
                {"track_index": 0, "lane_index": 1, "start_time": 8.0, "end_time": 24.0}),
                track)
        assert main_state(track) == before
        track.duplicate_clip_to_arrangement.assert_not_called()

    def test_track_without_take_lanes_is_refused(self):
        track = LiveTrack("Old Live", clips=[])
        with pytest.raises(RuntimeError, match="does not expose take lanes"):
            comp(track)


class TestFailures:
    def test_staging_failure_leaves_the_main_lane_alone(self):
        track = recorded_track()
        before, lanes = main_state(track), lane_state(track)
        track.on_create = lambda clip: setattr(clip, "refuse", {"start_marker"})
        with pytest.raises(RuntimeError, match="main lane was not changed"):
            comp(track, start_time=12.0, end_time=16.0)
        assert main_state(track) == before
        assert lane_state(track) == lanes

    def test_wrong_result_is_put_back_from_the_backups(self):
        track = recorded_track()
        track.cut_keeps_markers = True
        before, lanes = main_state(track), lane_state(track)
        with pytest.raises(RuntimeError, match="differs from what was asked.*put back as it "
                                               "was"):
            comp(track)
        assert main_state(track) == before
        assert lane_state(track) == lanes

    def test_refused_placement_is_put_back_and_the_staged_copy_removed(self):
        track = recorded_track()
        track.fail_duplicate_at = 8.0
        before, lanes = main_state(track), lane_state(track)
        with pytest.raises(RuntimeError, match="duplicate refused.*put back as it was"):
            comp(track)
        assert main_state(track) == before
        assert lane_state(track) == lanes

    def test_changed_take_lanes_are_a_failure(self):
        track = recorded_track()
        before = main_state(track)
        script = make_script(song=types.SimpleNamespace(tracks=[track], return_tracks=[]))
        states = iter([["before"], ["after"]])
        script._take_lanes_state = lambda _track: next(states)
        with pytest.raises(RuntimeError, match="the take lanes changed"):
            drive(script._comp_take_lane_region(
                {"track_index": 0, "lane_index": 1, "start_time": 8.0, "end_time": 24.0}),
                track)
        assert main_state(track) == before

    def test_failed_restore_says_where_the_backups_are(self):
        track = recorded_track()
        track.cut_keeps_markers = True
        script = make_script(song=types.SimpleNamespace(tracks=[track], return_tracks=[]))
        script._verified_duplicate = MagicMock(side_effect=RuntimeError("copy refused"))
        with pytest.raises(RuntimeError, match="Putting the main lane back failed .copy "
                                               "refused.; intact backups"):
            drive(script._comp_take_lane_region(
                {"track_index": 0, "lane_index": 1, "start_time": 8.0, "end_time": 24.0}),
                track)

    def test_stage_take_failure_after_clip_creation_removes_orphan(self):
        lane_clip = LiveClip("Keys", start_time=8.0, length=16.0, notes=[note(36, 4.0)])
        track = CompTrack("Keys", clips=[LiveClip("Old", 0.0, 32.0)])
        track.take_lanes = [Lane("Take", [lane_clip])]
        before = main_state(track)
        track.on_create = lambda clip: setattr(
            clip, "set_notes", MagicMock(side_effect=RuntimeError("notes refused")))
        with pytest.raises(RuntimeError, match="notes refused.*main lane was not changed"):
            comp(track, lane_index=0)
        assert main_state(track) == before

    def test_stage_take_multiple_clips_created_removes_orphans(self):
        track = recorded_track()
        before = main_state(track)
        real_create = track._create_audio

        def create_two(file_path, position):
            real_create(file_path, position)
            real_create(file_path, position)

        track.create_audio_clip = MagicMock(side_effect=create_two)
        with pytest.raises(RuntimeError, match="did not make one copy.*main lane was not changed"):
            comp(track)
        assert main_state(track) == before

    def test_backup_created_at_unexpected_beat_is_removed(self):
        track = recorded_track()
        before = main_state(track)
        real_dup = track._duplicate

        def misplaced_backup(clip, destination_time):
            real_dup(clip, destination_time + 5.0)

        track.duplicate_clip_to_arrangement = MagicMock(side_effect=misplaced_backup)
        with pytest.raises(RuntimeError, match="did not create the copy.*main lane was not "
                                               "changed"):
            comp(track)
        assert main_state(track) == before

    def test_restore_removes_placed_copy_that_moved_outside_comp_range(self):
        track = recorded_track()
        before, lanes = main_state(track), lane_state(track)
        real_commit = track.commit

        def drift_placed():
            real_commit()
            for clip in track.arrangement_clips:
                if clip.name == "Take 2" and abs(clip.start_time - 8.0) < 1e-6:
                    clip.start_time = 60.0
                    track._sort()

        track.commit = drift_placed
        with pytest.raises(RuntimeError, match="starts at beat 60.0, not 8.0.*put back as it "
                                               "was"):
            comp(track)
        assert main_state(track) == before
        assert lane_state(track) == lanes

    def test_restore_removes_placed_copy_shorter_than_tolerance_at_edge(self):
        track = recorded_track(main=[])
        before = main_state(track)
        real_commit = track.commit

        def shrink_placed():
            real_commit()
            for clip in track.arrangement_clips:
                if clip.name == "Take 2" and abs(clip.start_time - 8.0) < 1e-6:
                    clip._committed["loop_end"] = clip._committed["loop_start"] + 0.0005
                    clip._committed["end_marker"] = clip._committed["start_marker"] + 0.0005

        track.commit = shrink_placed
        with pytest.raises(RuntimeError, match="put back as it was"):
            comp(track)
        assert main_state(track) == before


class TestDispatch:
    def test_comp_is_a_main_thread_stepped_command(self):
        assert "comp_take_lane_region" in MAIN_THREAD_COMMANDS
        track = recorded_track()
        script = make_script(song=types.SimpleNamespace(tracks=[track], return_tracks=[]))
        script.schedule_message = committing_schedule(track)
        response = script._process_command({"type": "comp_take_lane_region", "params": {
            "track_index": 0, "lane_index": 1, "start_time": 8.0, "end_time": 24.0}})
        assert response["status"] == "success", response
        assert response["result"]["clip"]["start_marker"] == 16.0

    def test_refusal_is_an_error_reply(self):
        track = recorded_track()
        script = make_script(song=types.SimpleNamespace(tracks=[track], return_tracks=[]))
        script.schedule_message = committing_schedule(track)
        response = script._process_command({"type": "comp_take_lane_region", "params": {
            "track_index": 0, "lane_index": 7, "start_time": 8.0, "end_time": 24.0}})
        assert response["status"] == "error"
        assert "Take lane 8 does not exist" in response["message"]


class TestTool:
    def test_translates_indices_both_ways(self, monkeypatch):
        from MCP_Server import connection
        from MCP_Server.tools import take_lanes
        conn = MagicMock()
        conn.send_command.return_value = {
            "track_index": 1, "lane_index": 0, "clips": [{"clip_index": 2, "source": {
                "clip_index": 0}}], "replaced": []}
        monkeypatch.setattr(connection, "get_ableton_connection", lambda: conn)
        result = json.loads(take_lanes.comp_take_lane_region(None, 2, 1, 8, 24.5, -8))
        conn.send_command.assert_called_once_with("comp_take_lane_region", {
            "track_index": 1, "lane_index": 0, "start_time": 8.0, "end_time": 24.5,
            "shift_beats": -8.0})
        assert result == {"track_index": 2, "lane_index": 1, "clips": [
            {"clip_index": 3, "source": {"clip_index": 1}}], "replaced": []}

    @pytest.mark.parametrize("args,message", [
        ((0, 1, 8, 24), "track_index"),
        ((1, 0, 8, 24), "lane_index"),
        ((1, True, 8, 24), "lane_index"),
        ((1, 1, 24, 8), "end_time must be after start_time"),
        ((1, 1, 8, 8), "end_time must be after start_time"),
        ((1, 1, -1, 8), "start_time must not be negative"),
        ((1, 1, "8", 24), "start_time must be a number"),
        ((1, 1, 8, float("inf")), "end_time must be a number"),
        ((1, 1, 8, 24, False), "shift_beats must be a number"),
    ])
    def test_bad_arguments_fail_before_connecting(self, monkeypatch, args, message):
        from MCP_Server import connection
        from MCP_Server.tools import take_lanes
        conn = MagicMock()
        monkeypatch.setattr(connection, "get_ableton_connection", conn)
        reply = take_lanes.comp_take_lane_region(None, *args)
        assert reply.startswith("Error comping a take-lane region") and message in reply
        conn.assert_not_called()


class TestLoopedTake:
    @pytest.mark.parametrize("midi", [True, False])
    def test_loop_that_never_repeats_is_comped_unlooped(self, midi):
        riff = [note(36, 0.0), note(38, 4.5), note(43, 8.0), note(40, 15.0)]
        lane_clip = LiveClip("Take", start_time=8.0, length=16.0, midi=midi, looping=True,
                             loop=(0.0, 16.0), notes=riff if midi else ())
        if not midi:
            lane_clip.file_path, lane_clip.warp_markers = RECORDING, warp_markers()
        track = CompTrack("Keys", clips=[audio("Old", 0.0, 32.0)] if not midi else [])
        track.take_lanes = [Lane("Take", [lane_clip])]
        script, result = comp(track, lane_index=0, start_time=12.0, end_time=24.0)
        new = inside(track, 12.0, 24.0)[0]
        assert (new.looping, new.start_time, new.end_time, new.start_marker, new.end_marker) == \
            (False, 12.0, 24.0, 4.0, 16.0)
        if midi:
            assert [e[:2] for e in script._note_events(new)] == [(12.5, 38), (16.0, 43),
                                                                  (23.0, 40)]

    @pytest.mark.parametrize("loop,start_marker,warping", [
        ((0.0, 4.0), None, True), ((0.0, 16.0), 2.0, True), ((0.0, 16.0), None, False)])
    def test_loop_that_repeats_or_counts_seconds_is_refused(self, loop, start_marker, warping):
        lane_clip = LiveClip("Loop", start_time=8.0, length=16.0, midi=False, looping=True,
                             loop=loop, start_marker=start_marker, warping=warping)
        track = CompTrack("Gtr", clips=[])
        track.take_lanes = [Lane("Take", [lane_clip])]
        with pytest.raises(ValueError, match="is looped; turn its loop off"):
            comp(track, lane_index=0)
        track.create_audio_clip.assert_not_called()

    def test_looped_take_is_refused_even_whole(self):
        lane_clip = LiveClip("Loop", start_time=8.0, length=16.0, midi=False, looping=True,
                             loop=(0.0, 4.0))
        track = CompTrack("Gtr", clips=[audio("Old", 0.0, 32.0)])
        track.take_lanes = [Lane("Take", [lane_clip])]
        with pytest.raises(ValueError, match="is looped; turn its loop off"):
            comp(track, lane_index=0)
        track.create_audio_clip.assert_not_called()


class TestMismatchReport:
    def test_each_broken_promise_is_named(self):
        script = make_script()
        track = recorded_track()
        old_a, old_b, old_c = track.arrangement_clips
        lane_clip = track.take_lanes[1].arrangement_clips[0]
        gone = LiveClip("Gone", 40.0, 4.0, midi=False)
        moved = old_c.copy(21.0)
        piece = {"clip": lane_clip, "source": script._clip_snapshot(lane_clip), "start": 8.0,
                 "end": 24.0, "window": {"looping": False, "loop_start": 16.0,
                                         "loop_end": 32.0, "start_marker": 16.0,
                                         "end_marker": 32.0},
                 "placed": old_b, "events": [(1.0, 36, 1.0, 100.0, False)]}
        missing = dict(piece, placed=gone)
        track.arrangement_clips = [old_a, old_b, moved]
        untouched = [(gone, script._clip_snapshot(gone), 40.0),
                     (moved, script._clip_snapshot(old_c), 20.0)]
        wrong = script._comp_mismatches(track, [piece, missing], [], untouched, 8.0, 24.0, 0.0,
                                        [])
        text = "; ".join(wrong)
        for expected in ("2 other clip(s) left inside beats 8.0-24.0",
                         "the copy of 'Take 2' is gone",
                         "starts at beat 12.0, not 8.0",
                         "plays other notes than the take",
                         "clip 'Gone' at beat 40.0 is gone",
                         "clip 'Old C' at beat 20.0 changed: it moved",
                         "holds 3 clips where 4 were expected"):
            assert expected in text, (expected, text)


class TestStagingChecks:
    def test_no_copy_made_is_refused(self):
        track = recorded_track()
        track.create_audio_clip = MagicMock()
        before = main_state(track)
        with pytest.raises(RuntimeError, match="did not make one copy of take 'Take 2'"):
            comp(track)
        assert main_state(track) == before

    def test_warp_markers_given_as_dicts_are_compared(self):
        track = recorded_track()
        lane_clip = track.take_lanes[1].arrangement_clips[0]
        lane_clip.warp_markers = [{"sample_time": a, "beat_time": b} for a, b in FILE_WARP_MARKERS]
        comp(track)
        assert inside(track, 8.0, 24.0)[0].file_path == RECORDING

    def test_midi_copy_that_loses_notes_is_refused(self):
        lane_clip = LiveClip("Keys", start_time=8.0, length=16.0, notes=[note(36, 4.0)])
        track = CompTrack("Keys", clips=[])
        track.take_lanes = [Lane("Take", [lane_clip])]
        track.on_create = lambda clip: setattr(clip, "set_notes", lambda notes: None)
        with pytest.raises(RuntimeError, match="its notes differ from the take's"):
            comp(track, lane_index=0)
        assert track.arrangement_clips == []

    def test_placed_copy_with_other_warp_markers_is_reported(self):
        script = make_script()
        track = recorded_track(main=[])
        lane_clip = track.take_lanes[1].arrangement_clips[0]
        placed = take(2)
        placed.warp_markers = warp_markers([(0.0, 0.0)])
        track.arrangement_clips = [placed]
        piece = {"clip": lane_clip, "source": script._clip_snapshot(lane_clip), "start": 8.0,
                 "end": 24.0, "window": {"looping": False, "loop_start": 16.0,
                                         "loop_end": 32.0, "start_marker": 16.0,
                                         "end_marker": 32.0}, "placed": placed}
        wrong = script._comp_mismatches(track, [piece], [], [], 8.0, 24.0, 0.0, [])
        assert wrong == ["the copy of 'Take 2' has other warp markers than the take"]

    def test_staging_room_prevents_overlap_for_negative_midi_loop_start(self):
        lane_clip = LiveClip("Neg", start_time=8.0, length=16.0, loop=(-32.0, -16.0),
                             notes=[note(36, -30.0), note(40, -18.0)])
        track = CompTrack("Keys", clips=[LiveClip("Old", 0.0, 32.0)])
        track.take_lanes = [Lane("Take", [lane_clip])]
        script = make_script(song=types.SimpleNamespace(tracks=[track], return_tracks=[]))
        steps = script._comp_take_lane_region(
            {"track_index": 0, "lane_index": 0, "start_time": 8.0, "end_time": 24.0})
        while True:
            try:
                next(steps)
            except StopIteration:
                break
            track.commit()
            clips = sorted(track.arrangement_clips, key=lambda c: c.start_time)
            for first, second in zip(clips, clips[1:]):
                assert first.end_time <= second.start_time + 1e-9, (
                    (first.name, first.start_time, first.end_time),
                    (second.name, second.start_time, second.end_time))
        placed = inside(track, 8.0, 24.0)[0]
        assert (placed.loop_start, placed.loop_end) == (-32.0, -16.0)
        assert [e[:2] for e in script._note_events(placed)] == [(10.0, 36), (22.0, 40)]

    def test_staging_room_prevents_overlap_for_unwarped_audio_switched_to_warped(self):
        class LateWarpClip(StrictClip):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self._committed["warping"] = self.warping

            def commit(self):
                super().commit()
                self._committed["warping"] = self.warping

            @property
            def units(self):
                return 0.5 if self.is_audio_clip and not self._committed["warping"] else 1.0

        track = recorded_track()

        def create_unwarped(file_path, position):
            clip = LateWarpClip(file_path.rsplit("/", 1)[-1][:-4], start_time=position,
                                length=120.0, midi=False, warping=False, loop=(0.0, 60.0))
            clip.file_path = file_path
            track._add(clip)

        track.create_audio_clip = MagicMock(side_effect=create_unwarped)
        comp(track)
        assert main_state(track) == [
            ("Old A", 0.0, 8.0, 0.0, 8.0, "/Samples/Old A.wav"),
            ("Take 2", 8.0, 24.0, 16.0, 32.0, RECORDING),
            ("Old C", 24.0, 32.0, 4.0, 12.0, "/Samples/Old C.wav")]
