"""Unit tests for the Remote Script's loop read-back, arrangement clip notes,
and arrangement clip trim and split handlers.

The stubs follow Live. Song loop settings read back their old value until
the main-thread tick ends. Clip loop and marker settings read back at once
but only change the clip (its right edge, what a duplicate copies) when the
tick ends. A duplicate landing on part of another clip cuts that part out,
as pasting does, and the clip it cut keeps playing the rest as before.
"""
import copy as copy_module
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

TEMPO = 120.0


# ── Song with late loop settings ─────────────────────────────────────


def _late_song_setting(name):
    def get(self):
        return self._applied[name]

    def set(self, value):
        # Live checks a new loop start against the loop length it has applied.
        if name == "loop_start" and self.song_length is not None and \
                value + self._applied["loop_length"] > self.song_length:
            raise RuntimeError("Cannot set the Loopstart behind the Songlength")
        self._pending[name] = value

    return property(get, set)


class LateSong:
    """A Song whose loop settings, as in Live, keep their old values until the tick ends."""

    loop = _late_song_setting("loop")
    loop_start = _late_song_setting("loop_start")
    loop_length = _late_song_setting("loop_length")

    def __init__(self, loop=False, loop_start=0.0, loop_length=16.0, max_length=None,
                 song_length=None):
        self._applied = {"loop": loop, "loop_start": loop_start, "loop_length": loop_length}
        self._pending = {}
        self.max_length = max_length
        self.song_length = song_length
        self.tracks = []

    def commit(self):
        self._applied.update(self._pending)
        self._pending = {}
        if self.max_length is not None:
            self._applied["loop_length"] = min(self._applied["loop_length"], self.max_length)


# ── Clips and tracks that edit the way Live does ─────────────────────

_PAIRS = {"loop_start": ("loop_start", "loop_end"), "loop_end": ("loop_start", "loop_end"),
          "start_marker": ("start_marker", "end_marker"),
          "end_marker": ("start_marker", "end_marker")}


def _late_clip_setting(name):
    def get(self):
        return self._pending.get(name, self._committed[name])

    def set(self, value):
        if name in self.refuse:
            return
        if name in _PAIRS:
            low_name, high_name = _PAIRS[name]
            low = value if name == low_name else getattr(self, low_name)
            high = value if name == high_name else getattr(self, high_name)
            if low > high:
                raise RuntimeError("start after end")
        self._pending[name] = value

    return property(get, set)


class LiveClip:
    """An arrangement clip.

    Unlooped, its right edge follows its loop start and end (clip start and
    end); looped, its length is its own and the loop repeats inside it.
    Unwarped audio counts clip time in seconds of the file.
    """

    loop_start = _late_clip_setting("loop_start")
    loop_end = _late_clip_setting("loop_end")
    start_marker = _late_clip_setting("start_marker")
    end_marker = _late_clip_setting("end_marker")
    looping = _late_clip_setting("looping")

    def __init__(self, name="Riff", start_time=0.0, length=16.0, midi=True, looping=False,
                 loop=None, start_marker=None, warping=True, notes=()):
        units = 1.0 if midi or warping else 60.0 / TEMPO
        loop_start, loop_end = loop if loop is not None else (0.0, length * units)
        self._committed = {
            "loop_start": loop_start, "loop_end": loop_end,
            "start_marker": loop_start if start_marker is None else start_marker,
            "end_marker": loop_end, "looping": looping}
        self._pending = {}
        self._extent = length
        self.refuse = set()
        self.name = name
        self.start_time = start_time
        self.is_midi_clip = midi
        self.is_audio_clip = not midi
        self.warping = warping if not midi else False
        self.file_path = None if midi else "/Samples/" + name + ".wav"
        self.gain = 0.7
        self.pitch_coarse = 0
        self.pitch_fine = 0.0
        self.warp_mode = 4
        self.muted = False
        self.color = 0x112233
        self.notes = [dict(note, note_id=i) for i, note in enumerate(notes)]
        self.remove_does_nothing = False

    @property
    def units(self):
        """Clip-time units per song beat."""
        return 60.0 / TEMPO if self.is_audio_clip and not self.warping else 1.0

    @property
    def end_time(self):
        committed = self._committed
        if committed["looping"]:
            return self.start_time + self._extent
        return self.start_time + (committed["loop_end"] - committed["loop_start"]) / self.units

    def commit(self):
        was_looping, old_end = self._committed["looping"], self.end_time
        self._committed.update(self._pending)
        self._pending = {}
        if self._committed["looping"] and not was_looping:
            self._extent = old_end - self.start_time

    def copy(self, start_time):
        """A duplicate, made from the committed state only."""
        clip = LiveClip.__new__(LiveClip)
        clip.__dict__.update(copy_module.deepcopy(
            {k: v for k, v in self.__dict__.items() if k != "_pending"}))
        clip._pending = {}
        clip.start_time = start_time
        return clip

    def get_notes_extended(self, from_pitch, pitch_span, from_time, time_span):
        return tuple(types.SimpleNamespace(**note) for note in self.notes
                     if from_pitch <= note["pitch"] < from_pitch + pitch_span
                     and from_time <= note["start_time"] < from_time + time_span)

    def remove_notes_extended(self, from_pitch, pitch_span, from_time, time_span):
        if self.remove_does_nothing:
            return
        self.notes = [note for note in self.notes
                      if not (from_pitch <= note["pitch"] < from_pitch + pitch_span
                              and from_time <= note["start_time"] < from_time + time_span)]

    # Live's own edits when something lands on part of the clip.

    def cut_right(self, at):
        """Keep only the part before song beat *at*."""
        length = at - self.start_time
        if self._committed["looping"]:
            self._extent = length
        else:
            self._committed["loop_end"] = self._committed["loop_start"] + length * self.units
            self._committed["end_marker"] = self._committed["start_marker"] + length * self.units

    def cut_left(self, at):
        """Keep only the part from song beat *at*, still playing at the same times."""
        offset = at - self.start_time
        committed = self._committed
        if committed["looping"]:
            loop_start, loop_end = committed["loop_start"], committed["loop_end"]
            time = committed["start_marker"] + offset
            if time >= loop_end:
                time = loop_start + (time - loop_end) % (loop_end - loop_start)
            committed["start_marker"] = time
            self._extent -= offset
        else:
            committed["loop_start"] += offset * self.units
            committed["start_marker"] += offset * self.units
        self.start_time = at


class LiveTrack:
    def __init__(self, name="Bass", clips=(), cuts=True):
        self.name = name
        self.arrangement_clips = sorted(clips, key=lambda c: c.start_time)
        self.cuts = cuts
        # A broken Live whose cut moves what is left without moving its markers.
        self.cut_keeps_markers = False
        self.fail_duplicate_at = None
        self.duplicate_clip_to_arrangement = MagicMock(side_effect=self._duplicate)
        self.delete_clip = MagicMock(side_effect=self._delete)

    def commit(self):
        for clip in self.arrangement_clips:
            clip.commit()

    def _sort(self):
        self.arrangement_clips.sort(key=lambda c: c.start_time)

    def _duplicate(self, clip, destination_time):
        if self.fail_duplicate_at is not None and \
                abs(destination_time - self.fail_duplicate_at) < 1e-9:
            raise RuntimeError("duplicate refused")
        new = clip.copy(destination_time)
        if self.cuts:
            self._cut_out(destination_time, new.end_time)
        self.arrangement_clips.append(new)
        self._sort()

    def _delete(self, clip):
        self.arrangement_clips = [c for c in self.arrangement_clips if c is not clip]

    def _cut_out(self, low, high):
        for clip in list(self.arrangement_clips):
            start, end = clip.start_time, clip.end_time
            if end <= low or start >= high:
                continue
            if low <= start and end <= high:
                self._delete(clip)
            elif start < low and end > high:
                right = clip.copy(start)
                right.cut_left(high)
                clip.cut_right(low)
                self.arrangement_clips.append(right)
            elif start < low:
                clip.cut_right(low)
            else:
                # Live hands back a new clip object for what is left.
                rest = clip.copy(start)
                rest.cut_left(high)
                if self.cut_keeps_markers:
                    rest._committed = dict(clip._committed)
                self._delete(clip)
                self.arrangement_clips.append(rest)
        self._sort()


def make_script(song=None, tracks=()):
    script = AbletonMCP.__new__(AbletonMCP)
    if song is None:
        song = types.SimpleNamespace(tracks=list(tracks))
    script._song = song
    script.log_message = MagicMock()
    return script


def drive(steps, *parts):
    """Run a stepped handler, ending a Live tick (commit) at every yield."""
    try:
        while True:
            next(steps)
            for part in parts:
                part.commit()
    except StopIteration as done:
        return done.value


def committing_schedule(*parts):
    """schedule_message that ends the tick, then runs the scheduled function."""
    def schedule(_delay, fn):
        for part in parts:
            part.commit()
        fn()
    return MagicMock(side_effect=schedule)


def snapshot(clip):
    keys = ("name", "start_time", "end_time", "looping", "loop_start", "loop_end",
            "start_marker", "end_marker", "muted", "color")
    return {key: getattr(clip, key) for key in keys}


def note(pitch, start, duration=0.5, velocity=100, mute=False):
    return {"pitch": pitch, "start_time": start, "duration": duration,
            "velocity": velocity, "mute": mute}


RIFF = [note(36, 0.0, 1.0), note(38, 4.5, 0.25, 90), note(43, 8.0), note(40, 15.75, 0.25, 64, True)]


# ── #13 loop read-back ───────────────────────────────────────────────


class TestLoopReadback:
    def _send(self, song, params):
        script = make_script(song)
        script.schedule_message = committing_schedule(song)
        return script._process_command({"type": "set_arrangement_loop", "params": params})

    def test_enable_reports_applied_state(self):
        song = LateSong(loop=False, loop_start=280.0, loop_length=56.0)
        response = self._send(song, {"enabled": True})
        assert response["status"] == "success"
        assert response["result"]["enabled"] is True
        assert (response["result"]["start"], response["result"]["length"]) == (280.0, 56.0)

    def test_disable_reports_applied_state(self):
        song = LateSong(loop=True, loop_start=104.0, loop_length=8.0)
        response = self._send(song, {"enabled": False})
        assert response["result"]["enabled"] is False
        assert song.loop is False

    def test_move_reports_applied_region(self):
        song = LateSong(loop=True, loop_start=0.0, loop_length=16.0)
        response = self._send(song, {"enabled": True, "start": 32.0, "length": 8.0})
        assert (response["result"]["start"], response["result"]["length"]) == (32.0, 8.0)
        assert response["result"]["requested"] == {"enabled": True, "start": 32.0,
                                                   "length": 8.0}

    def test_loop_can_start_at_beat_zero(self):
        song = LateSong(loop=True, loop_start=64.0, loop_length=8.0)
        response = self._send(song, {"enabled": True, "start": 0.0, "length": 4.0})
        assert (response["result"]["start"], response["result"]["length"]) == (0.0, 4.0)

    def test_move_that_shortens_the_loop_fits_inside_the_song(self):
        song = LateSong(loop=False, loop_start=0.0, loop_length=480.0, song_length=512.0)
        response = self._send(song, {"enabled": False, "start": 280.0, "length": 56.0})
        assert response["status"] == "success", response
        assert (response["result"]["start"], response["result"]["length"]) == (280.0, 56.0)
        assert response["result"]["requested"] == {"enabled": False, "start": 280.0,
                                                   "length": 56.0}

    def test_refused_region_leaves_the_loop_switch_alone(self):
        song = LateSong(loop=False, loop_start=0.0, loop_length=480.0, song_length=512.0)
        response = self._send(song, {"enabled": True, "start": 400.0})
        assert response["status"] == "error"
        assert "behind the Songlength" in response["message"]
        assert song.loop is False

    def test_shrink_error_is_logged_and_reported(self):
        song = LateSong(loop_length=16.0)
        song._applied.pop("loop_length")
        script = make_script(song)
        script.schedule_message = committing_schedule(song)
        response = script._process_command({"type": "set_arrangement_loop", "params": {
            "enabled": True, "start": 0.0, "length": 4.0}})
        assert response["status"] == "error"
        script.log_message.assert_called()

    def test_reply_shows_what_live_applied_when_it_differs(self):
        song = LateSong(loop=False, max_length=12.0)
        response = self._send(song, {"enabled": True, "start": 8.0, "length": 64.0})
        assert response["result"]["length"] == 12.0
        assert response["result"]["requested"]["length"] == 64.0

    def test_read_back_error_is_logged_and_reported(self):
        song = LateSong()
        script = make_script(song)

        def explode_on_read_back(delay, fn):
            if delay == 1:
                song._applied = {}
            fn()
        script.schedule_message = MagicMock(side_effect=explode_on_read_back)
        response = script._process_command({"type": "set_arrangement_loop",
                                            "params": {"enabled": True}})
        assert response["status"] == "error"
        assert any("reading back" in c.args[0] for c in script.log_message.call_args_list)


# ── #23 clip info reports markers ────────────────────────────────────


class TestClipInfoMarkers:
    def test_markers_are_reported_with_the_existing_keys(self):
        clip = LiveClip(start_time=312.0, length=16.0, looping=True, loop=(0.0, 4.0),
                        start_marker=1.0)
        info = make_script()._get_arrangement_clip_info(clip)
        assert info == {"name": "Riff", "start_time": 312.0, "end_time": 328.0, "length": 16.0,
                        "is_midi": True, "is_audio": False, "muted": False, "color": 0x112233,
                        "looping": True, "loop_start": 0.0, "loop_end": 4.0,
                        "start_marker": 1.0, "end_marker": 4.0}

    def test_arrangement_info_lists_markers(self):
        track = LiveTrack(clips=[LiveClip(start_time=312.0, length=16.0)])
        track.has_midi_input, track.has_audio_input = True, False
        song = types.SimpleNamespace(
            tracks=[track], is_playing=False, tempo=TEMPO, signature_numerator=4,
            signature_denominator=4, current_song_time=0.0, song_length=400.0, loop=False,
            loop_start=0.0, loop_length=16.0, arrangement_overdub=False, back_to_arranger=False)
        clip = make_script(song)._get_arrangement_info(-1)["tracks"][0]["arrangement_clips"][0]
        assert (clip["start_marker"], clip["end_marker"]) == (0.0, 16.0)


# ── #22 notes ────────────────────────────────────────────────────────


class TestGetArrangementClipNotes:
    def _read(self, clip, **params):
        track = LiveTrack(clips=[clip])
        return make_script(tracks=[track])._get_arrangement_clip_notes(
            dict({"track_index": 0, "clip_index": 0}, **params))

    def test_reads_each_note_with_clip_and_song_beats(self):
        clip = LiveClip(start_time=312.0, length=16.0, notes=RIFF + [note(50, 20.0)])
        result = self._read(clip)
        assert result["note_count"] == 4
        assert (result["range_start"], result["range_end"]) == (0.0, 16.0)
        assert result["notes"] == [
            {"pitch": 36, "start_time": 0.0, "duration": 1.0, "velocity": 100, "mute": False,
             "song_time": 312.0},
            {"pitch": 38, "start_time": 4.5, "duration": 0.25, "velocity": 90, "mute": False,
             "song_time": 316.5},
            {"pitch": 43, "start_time": 8.0, "duration": 0.5, "velocity": 100, "mute": False,
             "song_time": 320.0},
            {"pitch": 40, "start_time": 15.75, "duration": 0.25, "velocity": 64, "mute": True,
             "song_time": 327.75},
        ]
        assert result["clip"]["index"] == 0
        assert result["clip"]["start_marker"] == 0.0

    def test_range_limits_the_notes(self):
        clip = LiveClip(start_time=312.0, length=16.0, notes=RIFF)
        result = self._read(clip, start=4.0, end=15.0)
        assert [n["pitch"] for n in result["notes"]] == [38, 43]

    def test_hidden_note_has_no_song_time(self):
        clip = LiveClip(start_time=312.0, length=16.0, notes=RIFF + [note(50, 20.0)])
        result = self._read(clip, start=0.0, end=32.0)
        assert result["notes"][-1] == dict(note(50, 20.0), song_time=None)

    def test_looped_clip_song_times_follow_start_marker_and_loop(self):
        clip = LiveClip(start_time=100.0, length=16.0, looping=True, loop=(0.0, 4.0),
                        start_marker=2.0, notes=[note(36, 0.0), note(38, 3.0)])
        result = self._read(clip)
        assert (result["range_start"], result["range_end"]) == (0.0, 4.0)
        times = {n["pitch"]: n["song_time"] for n in result["notes"]}
        assert times == {38: 101.0, 36: 102.0}

    def test_dict_notes_are_read_too(self):
        clip = LiveClip(start_time=0.0, length=4.0)
        clip.get_notes_extended = MagicMock(return_value=[note(60, 1.0)])
        result = self._read(clip)
        assert result["notes"] == [dict(note(60, 1.0), song_time=1.0)]
        clip.get_notes_extended.assert_called_once_with(0, 128, 0.0, 4.0)

    @pytest.mark.parametrize("clip,params,message", [
        (LiveClip(midi=False), {}, "audio clip"),
        (LiveClip(), {"start": 8.0, "end": 8.0}, "must be after"),
    ])
    def test_refusals_are_logged(self, clip, params, message):
        track = LiveTrack(clips=[clip])
        script = make_script(tracks=[track])
        with pytest.raises(ValueError, match=message):
            script._get_arrangement_clip_notes(dict({"track_index": 0, "clip_index": 0},
                                                    **params))
        script.log_message.assert_called()


class TestRemoveArrangementClipNotes:
    def _remove(self, clip, **params):
        track = LiveTrack(clips=[clip])
        script = make_script(tracks=[track])
        return drive(script._remove_arrangement_clip_notes(
            dict({"track_index": 0, "clip_index": 0}, **params)), track)

    def test_removes_only_the_range_and_the_rest_reads_back(self):
        clip = LiveClip(start_time=312.0, length=16.0, notes=RIFF)
        result = self._remove(clip, start=4.0, end=9.0)
        assert result["removed"] == 2
        assert [n["pitch"] for n in result["removed_notes"]] == [38, 43]
        assert result["remaining"] == 2
        left = make_script(tracks=[LiveTrack(clips=[clip])])._get_arrangement_clip_notes(
            {"track_index": 0, "clip_index": 0})
        assert [(n["pitch"], n["start_time"]) for n in left["notes"]] == [(36, 0.0),
                                                                           (40, 15.75)]

    def test_pitch_limits_the_removal(self):
        clip = LiveClip(start_time=0.0, length=16.0,
                        notes=[note(36, 0.0), note(38, 0.0), note(36, 8.0)])
        result = self._remove(clip, pitch=36)
        assert result["removed"] == 2
        assert [n["pitch"] for n in clip.notes] == [38]

    def test_note_left_in_range_is_an_error(self):
        clip = LiveClip(start_time=0.0, length=16.0, notes=RIFF)
        clip.remove_does_nothing = True
        with pytest.raises(RuntimeError, match="Live left 4 note"):
            self._remove(clip)

    def test_audio_clip_is_refused(self):
        with pytest.raises(ValueError, match="audio clip"):
            self._remove(LiveClip(midi=False))


# ── #23 bounds ───────────────────────────────────────────────────────


class TestSetArrangementClipBounds:
    def _bounds(self, track, **params):
        script = make_script(tracks=[track])
        return drive(script._set_arrangement_clip_bounds(
            dict({"track_index": 0, "clip_index": 0}, **params)), track)

    def test_looped_clip_keeps_its_loop(self):
        clip = LiveClip(start_time=64.0, length=16.0, looping=True, loop=(0.0, 4.0))
        track = LiveTrack(clips=[clip])
        result = self._bounds(track, start_marker=1.0, end_marker=3.0)
        assert (clip.start_marker, clip.end_marker) == (1.0, 3.0)
        assert (clip.looping, clip.loop_start, clip.loop_end) == (True, 0.0, 4.0)
        assert clip.end_time == 80.0
        assert result["previous"] == {"start_marker": 0.0, "end_marker": 4.0,
                                      "loop_start": 0.0, "loop_end": 4.0}
        assert result["clip"]["start_marker"] == 1.0

    def test_unlooped_clip_plays_its_new_markers(self):
        clip = LiveClip(start_time=64.0, length=16.0, notes=RIFF)
        track = LiveTrack(clips=[clip])
        result = self._bounds(track, start_marker=2.0, end_marker=10.0)
        assert (clip.looping, clip.loop_start, clip.loop_end) == (False, 2.0, 10.0)
        assert (clip.start_marker, clip.end_marker) == (2.0, 10.0)
        assert clip.end_time == 72.0
        assert result["previous_end_time"] == 80.0

    def test_one_marker_keeps_the_other(self):
        clip = LiveClip(start_time=0.0, length=16.0)
        self._bounds(LiveTrack(clips=[clip]), end_marker=24.0)
        assert (clip.start_marker, clip.end_marker, clip.end_time) == (0.0, 24.0, 24.0)

    def test_start_past_old_end_is_set_in_an_order_live_accepts(self):
        clip = LiveClip(start_time=0.0, length=4.0)
        self._bounds(LiveTrack(clips=[clip]), start_marker=6.0, end_marker=8.0)
        assert (clip.start_marker, clip.end_marker) == (6.0, 8.0)

    @pytest.mark.parametrize("params,message", [
        ({}, "Give start_marker"),
        ({"start_marker": 4.0, "end_marker": 2.0}, "must be after"),
    ])
    def test_bad_requests_are_refused(self, params, message):
        with pytest.raises(ValueError, match=message):
            self._bounds(LiveTrack(clips=[LiveClip()]), **params)

    def test_refused_write_is_put_back(self):
        clip = LiveClip(start_time=64.0, length=16.0, looping=True, loop=(0.0, 4.0))
        clip.refuse = {"end_marker"}
        before = snapshot(clip)
        with pytest.raises(RuntimeError, match="put back"):
            self._bounds(LiveTrack(clips=[clip]), start_marker=1.0, end_marker=3.0)
        assert snapshot(clip) == before


# ── #23 split and end ────────────────────────────────────────────────


def _events(script, clip):
    return script._note_events(clip)


class TestSplitArrangementClip:
    def _split(self, track, beat, clip_index=0):
        script = make_script(tracks=[track])
        return script, drive(script._split_arrangement_clip(
            {"track_index": 0, "clip_index": clip_index, "beat": beat}), track)

    def test_midi_clip_splits_into_two_that_play_the_same_notes(self):
        clip = LiveClip(start_time=312.0, length=16.0, notes=RIFF)
        after = LiveClip("Next", start_time=344.0, length=8.0)
        track = LiveTrack(clips=[clip, after])
        script = make_script(tracks=[track])
        played = _events(script, clip)
        script, result = self._split(track, 320.0)
        left, right = result["left"], result["right"]
        assert (left["start_time"], left["end_time"], left["index"]) == (312.0, 320.0, 0)
        assert (right["start_time"], right["end_time"], right["index"]) == (320.0, 328.0, 1)
        assert (right["start_marker"], right["loop_end"], right["looping"]) == (8.0, 16.0, False)
        assert result["original"] == {"start_time": 312.0, "end_time": 328.0}
        pieces = track.arrangement_clips
        assert [(c.start_time, c.end_time) for c in pieces] == [(312.0, 320.0), (320.0, 328.0),
                                                                (344.0, 352.0)]
        assert sorted(_events(script, pieces[0]) + _events(script, pieces[1])) == played
        assert pieces[2] is after and pieces[2].end_time == 352.0

    def test_looped_midi_clip_pieces_keep_the_loop(self):
        clip = LiveClip(start_time=0.0, length=16.0, looping=True, loop=(0.0, 4.0),
                        notes=[note(36, 0.0), note(38, 1.5), note(41, 3.0)])
        track = LiveTrack(clips=[clip])
        script = make_script(tracks=[track])
        played = _events(script, clip)
        script, result = self._split(track, 6.0)
        for piece in (result["left"], result["right"]):
            assert (piece["looping"], piece["loop_start"], piece["loop_end"]) == (True, 0.0, 4.0)
        assert result["right"]["start_marker"] == 2.0
        left, right = track.arrangement_clips
        assert sorted(_events(script, left) + _events(script, right)) == played

    def test_warped_audio_clip_splits_at_the_beat(self):
        clip = LiveClip("Gtr", start_time=32.0, length=16.0, midi=False, warping=True)
        track = LiveTrack(clips=[clip])
        _, result = self._split(track, 36.0)
        assert (result["left"]["end_time"], result["right"]["start_time"]) == (36.0, 36.0)
        assert result["right"]["start_marker"] == 4.0
        assert result["right"]["file_path"] == "/Samples/Gtr.wav"

    def test_unwarped_audio_clip_splits_at_the_matching_second(self):
        clip = LiveClip("Vox", start_time=32.0, length=16.0, midi=False, warping=False,
                        loop=(60.0, 68.0))
        track = LiveTrack(clips=[clip])
        _, result = self._split(track, 40.0)
        assert result["left"]["loop_end"] == pytest.approx(64.0)
        assert result["right"]["start_marker"] == pytest.approx(64.0)
        assert result["right"]["end_time"] == pytest.approx(48.0)

    @pytest.mark.parametrize("beat", [312.0, 328.0, 300.0, 400.0])
    def test_beat_must_be_inside_the_clip(self, beat):
        track = LiveTrack(clips=[LiveClip(start_time=312.0, length=16.0)])
        with pytest.raises(ValueError, match="not inside"):
            self._split(track, beat)
        assert len(track.arrangement_clips) == 1

    def test_original_is_left_alone_when_live_does_not_cut_the_copy(self):
        clip = LiveClip(start_time=312.0, length=16.0, notes=RIFF)
        before = snapshot(clip)
        track = LiveTrack(clips=[clip], cuts=False)
        with pytest.raises(RuntimeError, match="No clip starts at beat .*original clip was "
                                               "not changed"):
            self._split(track, 320.0)
        assert track.arrangement_clips == [clip]
        assert snapshot(clip) == before

    def test_wrong_content_after_the_cut_is_put_back(self):
        clip = LiveClip(start_time=312.0, length=16.0, notes=RIFF)
        before = snapshot(clip)
        track = LiveTrack(clips=[clip])
        track.cut_keeps_markers = True
        with pytest.raises(RuntimeError, match="differs from the original.*original clip was "
                                               "put back at beat 312"):
            self._split(track, 320.0)
        assert len(track.arrangement_clips) == 1
        restored = track.arrangement_clips[0]
        assert snapshot(restored) == before
        assert restored.notes == clip.notes

    def test_failed_put_back_keeps_the_backup(self):
        clip = LiveClip(start_time=312.0, length=16.0)
        track = LiveTrack(clips=[clip])
        track.cut_keeps_markers = True
        track.fail_duplicate_at = 312.0
        with pytest.raises(RuntimeError, match="an intact copy is kept at beat 344"):
            self._split(track, 320.0)
        assert [c.start_time for c in track.arrangement_clips] == [344.0]

    def test_mismatches_name_every_difference(self):
        script = make_script()
        original = LiveClip(start_time=0.0, length=16.0, notes=RIFF)
        before = script._clip_snapshot(original)
        events = script._note_events(original)
        left = LiveClip(start_time=0.0, length=8.0, notes=RIFF)
        right = LiveClip(start_time=8.0, length=10.0, loop=(0.0, 10.0), notes=RIFF)
        stray = LiveClip("Stray", start_time=12.0, length=2.0)
        track = LiveTrack(clips=[left, right, stray])
        wrong = script._split_mismatches(track, before, events, left, right, 0.0, 8.0, 16.0,
                                         8.0)
        assert "1 other clip(s) inside the original's range" in wrong
        assert "right ends at beat 18.0, not 16.0" in wrong
        assert any(w.startswith("right loop_end: expected 16.0, got 10.0") for w in wrong)
        assert any(w.startswith("the pieces play") for w in wrong)

    def test_clip_time_outside_the_clip_is_refused(self):
        script = make_script()
        with pytest.raises(ValueError, match="not inside"):
            script._clip_time_at(LiveClip(start_time=0.0, length=4.0), 9.0)

    def test_empty_loop_plays_nothing(self):
        clip = LiveClip(start_time=0.0, length=4.0, looping=True, loop=(2.0, 2.0),
                        notes=[note(36, 2.0)])
        script = make_script()
        assert script._first_song_time(clip, 2.0) is None
        assert script._note_events(clip) == []

    def test_too_many_notes_to_verify_is_refused(self):
        clip = LiveClip(start_time=0.0, length=64.0, looping=True, loop=(0.0, 1.0),
                        notes=[note(36, 0.0)])
        track = LiveTrack(clips=[clip])
        script = make_script(tracks=[track])
        script.MAX_NOTE_EVENTS = 10
        with pytest.raises(ValueError, match="too many to verify"):
            drive(script._split_arrangement_clip(
                {"track_index": 0, "clip_index": 0, "beat": 8.0}), track)
        assert track.arrangement_clips == [clip]


class TestSetArrangementClipEnd:
    def _end(self, track, end_beat, clip_index=0):
        script = make_script(tracks=[track])
        return script, drive(script._set_arrangement_clip_end(
            {"track_index": 0, "clip_index": clip_index, "end_beat": end_beat}), track)

    def test_looped_clip_is_trimmed_and_keeps_its_loop(self):
        clip = LiveClip(start_time=0.0, length=16.0, looping=True, loop=(0.0, 4.0),
                        start_marker=1.0, notes=[note(36, 0.0), note(38, 2.0)])
        after = LiveClip("Next", start_time=32.0, length=8.0)
        track = LiveTrack(clips=[clip, after])
        script = make_script(tracks=[track])
        played = [e for e in _events(script, clip) if e[0] < 10.0]
        script, result = self._end(track, 10.0)
        trimmed = track.arrangement_clips[0]
        assert result["method"] == "split"
        assert result["previous_end_time"] == 16.0
        assert (trimmed.start_time, trimmed.end_time) == (0.0, 10.0)
        assert (trimmed.looping, trimmed.loop_start, trimmed.loop_end,
                trimmed.start_marker) == (True, 0.0, 4.0, 1.0)
        assert _events(script, trimmed) == played
        assert [c.start_time for c in track.arrangement_clips] == [0.0, 32.0]

    def test_unlooped_clip_is_trimmed(self):
        clip = LiveClip(start_time=312.0, length=16.0, notes=RIFF)
        track = LiveTrack(clips=[clip])
        _, result = self._end(track, 324.0)
        trimmed = track.arrangement_clips[0]
        assert (trimmed.end_time, trimmed.looping, trimmed.loop_start,
                trimmed.start_marker) == (324.0, False, 0.0, 0.0)
        assert result["clip"]["end_time"] == 324.0
        assert len(track.arrangement_clips) == 1

    def test_unwarped_audio_clip_is_trimmed(self):
        clip = LiveClip("Vox", start_time=0.0, length=16.0, midi=False, warping=False,
                        loop=(10.0, 18.0))
        track = LiveTrack(clips=[clip])
        self._end(track, 12.0)
        trimmed = track.arrangement_clips[0]
        assert trimmed.end_time == pytest.approx(12.0)
        assert trimmed.loop_end == pytest.approx(16.0)

    def test_unlooped_clip_can_be_lengthened(self):
        clip = LiveClip(start_time=0.0, length=16.0)
        track = LiveTrack(clips=[clip])
        _, result = self._end(track, 20.0)
        assert result["method"] == "markers"
        assert (clip.end_time, clip.loop_end, clip.end_marker, clip.looping) == (20.0, 20.0,
                                                                                 20.0, False)

    def test_looped_clip_cannot_be_lengthened(self):
        clip = LiveClip(start_time=0.0, length=16.0, looping=True, loop=(0.0, 4.0))
        before = snapshot(clip)
        with pytest.raises(ValueError, match="no call that lengthens a looped"):
            self._end(LiveTrack(clips=[clip]), 20.0)
        assert snapshot(clip) == before

    def test_lengthening_into_another_clip_is_refused(self):
        track = LiveTrack(clips=[LiveClip(start_time=0.0, length=16.0),
                                 LiveClip("Next", start_time=18.0, length=4.0)])
        with pytest.raises(ValueError, match="would run into Next"):
            self._end(track, 20.0)

    def test_lengthening_live_refuses_is_put_back(self):
        clip = LiveClip(start_time=0.0, length=16.0)
        clip.refuse = {"loop_end"}
        before = snapshot(clip)
        with pytest.raises(RuntimeError, match="put back"):
            self._end(LiveTrack(clips=[clip]), 20.0)
        assert snapshot(clip) == before

    def test_same_end_changes_nothing(self):
        clip = LiveClip(start_time=0.0, length=16.0)
        track = LiveTrack(clips=[clip])
        _, result = self._end(track, 16.0)
        assert result["method"] == "unchanged"
        track.duplicate_clip_to_arrangement.assert_not_called()

    def test_end_at_or_before_start_is_refused(self):
        with pytest.raises(ValueError, match="must be after the clip's start"):
            self._end(LiveTrack(clips=[LiveClip(start_time=8.0)]), 8.0)


# ── command routing and errors ───────────────────────────────────────


def _one_step(result):
    yield
    return result


class TestDispatch:
    @pytest.mark.parametrize("command,handler", [
        ("remove_arrangement_clip_notes", "_remove_arrangement_clip_notes"),
        ("set_arrangement_clip_bounds", "_set_arrangement_clip_bounds"),
        ("set_arrangement_clip_end", "_set_arrangement_clip_end"),
        ("split_arrangement_clip", "_split_arrangement_clip"),
    ])
    def test_writes_run_as_stepped_handlers(self, command, handler):
        script = make_script()
        script.schedule_message = MagicMock(side_effect=lambda _delay, fn: fn())
        params = {"track_index": 1, "clip_index": 2}
        setattr(script, handler, MagicMock(return_value=_one_step({"ok": command})))
        response = script._process_command({"type": command, "params": params})
        assert response == {"status": "success", "result": {"ok": command}}
        getattr(script, handler).assert_called_once_with(params)
        assert [c.args[0] for c in script.schedule_message.call_args_list] == [0, 1]

    def test_loop_runs_as_a_stepped_handler(self):
        script = make_script()
        script.schedule_message = MagicMock(side_effect=lambda _delay, fn: fn())
        script._set_arrangement_loop_steps = MagicMock(return_value=_one_step({"ok": 1}))
        response = script._process_command({"type": "set_arrangement_loop", "params": {
            "enabled": False, "start": 1.0, "length": 2.0}})
        assert response == {"status": "success", "result": {"ok": 1}}
        script._set_arrangement_loop_steps.assert_called_once_with(False, 1.0, 2.0)

    def test_cue_points_run_as_stepped_handlers(self):
        script = make_script()
        script.schedule_message = MagicMock(side_effect=lambda _delay, fn: fn())
        script._create_cue_point = MagicMock(
            return_value=_one_step({"time": 326.0, "name": "MUTE"}))
        response = script._process_command({"type": "create_cue_point", "params": {
            "time": 326.0, "name": "MUTE"}})
        assert response == {"status": "success", "result": {"time": 326.0, "name": "MUTE"}}
        script._create_cue_point.assert_called_once_with(326.0, "MUTE")
        assert [c.args[0] for c in script.schedule_message.call_args_list] == [0, 1]

        script.schedule_message.reset_mock()
        script._delete_cue_point = MagicMock(
            return_value=_one_step({"deleted": True, "time": 326.0, "name": "MUTE"}))
        response = script._process_command({"type": "delete_cue_point", "params": {"time": 326.0}})
        assert response == {"status": "success",
                            "result": {"deleted": True, "time": 326.0, "name": "MUTE"}}
        script._delete_cue_point.assert_called_once_with(326.0)
        assert [c.args[0] for c in script.schedule_message.call_args_list] == [0, 1]

    def test_notes_read_runs_inline(self):
        script = make_script()
        script.schedule_message = MagicMock()
        script._get_arrangement_clip_notes = MagicMock(return_value={"notes": []})
        params = {"track_index": 0, "clip_name": "Riff"}
        response = script._process_command({"type": "get_arrangement_clip_notes",
                                            "params": params})
        assert response == {"status": "success", "result": {"notes": []}}
        script._get_arrangement_clip_notes.assert_called_once_with(params)
        script.schedule_message.assert_not_called()

    @pytest.mark.parametrize("handler,params", [
        ("_remove_arrangement_clip_notes", {}),
        ("_set_arrangement_clip_bounds", {"start_marker": 1.0}),
        ("_set_arrangement_clip_end", {"end_beat": 4.0}),
        ("_split_arrangement_clip", {"beat": 2.0}),
    ])
    def test_stepped_handler_errors_are_logged(self, handler, params):
        script = make_script(tracks=[LiveTrack(clips=[LiveClip()])])
        with pytest.raises(IndexError):
            next(getattr(script, handler)(dict(params, track_index=5, clip_index=0)))
        script.log_message.assert_called()

    @pytest.mark.parametrize("handler,name", [
        ("_set_arrangement_clip_end", "end_beat"),
        ("_split_arrangement_clip", "beat"),
    ])
    def test_missing_beat_is_refused(self, handler, name):
        script = make_script(tracks=[LiveTrack(clips=[LiveClip()])])
        with pytest.raises(ValueError, match="Give " + name):
            next(getattr(script, handler)({"track_index": 0, "clip_index": 0}))

    def test_read_error_is_logged(self):
        script = make_script(tracks=[])
        with pytest.raises(IndexError):
            script._get_arrangement_clip_notes({"track_index": 0, "clip_index": 0})
        script.log_message.assert_called()


# ── #47 cue points with late playhead updates ────────────────────────


class LateCue:
    """A cue point whose rename, like Live's, applies when the tick ends."""

    def __init__(self, name, time, refuse_rename=False):
        self._applied_name = name
        self._pending_name = None
        self.time = float(time)
        self.refuse_rename = refuse_rename
        self.renamed_on_tick = False

    @property
    def name(self):
        return self._applied_name

    @name.setter
    def name(self, value):
        self.renamed_on_tick = True
        if not self.refuse_rename:
            self._pending_name = value

    def commit(self):
        if self._pending_name is not None:
            self._applied_name = self._pending_name
            self._pending_name = None


class LateCueSong(LateSong):
    """A Song whose current_song_time and cue toggles apply on the next tick.

    set_or_delete_cue() always acts on the *applied* current_song_time, never
    on an uncommitted write, so immediate-toggle code reproduces issue #47.
    """

    def __init__(self, current_song_time=0.0, cue_points=(), playhead_delay=1,
                 playhead_stuck=False, toggle_mode="normal", stray_time=None,
                 refuse_rename=False, drop_after_rename=False, inject_cue_on_commit=None,
                 grid_beats=None):
        super().__init__()
        self._applied["current_song_time"] = float(current_song_time)
        self._cue_points = list(cue_points)
        self._pending_cues = None
        self._next_default_num = len(self._cue_points) + 1
        self.playhead_delay = playhead_delay
        self.playhead_stuck = playhead_stuck
        self._pending_time = None
        self._ticks_left = 0
        self.toggle_mode = toggle_mode
        self.stray_time = stray_time
        self.refuse_rename = refuse_rename
        self.drop_after_rename = drop_after_rename
        self.inject_cue_on_commit = inject_cue_on_commit
        self.grid_beats = grid_beats
        self.toggle_calls = []

    @property
    def current_song_time(self):
        return self._applied["current_song_time"]

    @current_song_time.setter
    def current_song_time(self, value):
        self._pending_time = float(value)
        self._ticks_left = self.playhead_delay

    @property
    def cue_points(self):
        return tuple(self._cue_points)

    def set_or_delete_cue(self):
        at = self._applied["current_song_time"]
        self.toggle_calls.append(at)
        if self.toggle_mode == "noop":
            return
        if self.toggle_mode == "wrong_time":
            wrong = self.stray_time if self.stray_time is not None else at + 5.0
            new_cue = LateCue(str(self._next_default_num), wrong, refuse_rename=self.refuse_rename)
            self._next_default_num += 1
            self._pending_cues = list(self._cue_points) + [new_cue]
            return
        if self.toggle_mode == "delete_wrong":
            # Delete a different cue than the one at `at`.
            others = [cp for cp in self._cue_points if abs(cp.time - at) >= 0.01]
            if others:
                victim = others[0]
                self._pending_cues = [cp for cp in self._cue_points if cp is not victim]
            return
        if self.toggle_mode == "delete_adds_stray":
            kept = [cp for cp in self._cue_points if abs(cp.time - at) >= 0.01]
            kept.append(LateCue("Stray", at + 4.0))
            self._pending_cues = kept
            return

        for i, cp in enumerate(self._cue_points):
            if abs(cp.time - at) < 0.01:
                self._pending_cues = self._cue_points[:i] + self._cue_points[i + 1:]
                return
        place_at = at
        if self.grid_beats:
            place_at = round(at / self.grid_beats) * self.grid_beats
        new_cue = LateCue(str(self._next_default_num), place_at, refuse_rename=self.refuse_rename)
        self._next_default_num += 1
        self._pending_cues = list(self._cue_points) + [new_cue]

    def commit(self):
        super().commit()
        if self._pending_time is not None and not self.playhead_stuck:
            self._ticks_left -= 1
            if self._ticks_left <= 0:
                self._applied["current_song_time"] = self._pending_time
                self._pending_time = None
                if self.inject_cue_on_commit is not None:
                    self._cue_points.append(self.inject_cue_on_commit)
                    self.inject_cue_on_commit = None
        if self._pending_cues is not None:
            self._cue_points = self._pending_cues
            self._pending_cues = None
        for cp in list(self._cue_points):
            was_renamed = cp.renamed_on_tick
            cp.commit()
            if was_renamed and self.drop_after_rename:
                self._cue_points.remove(cp)


class TestCuePointsLateSong:
    def _send(self, song, command_type, params):
        script = make_script(song)
        script.schedule_message = committing_schedule(song)
        return script._process_command({"type": command_type, "params": params}), script

    def test_create_waits_for_playhead_and_applies_name(self):
        song = LateCueSong(current_song_time=323.717,
                           cue_points=[LateCue("Intro", 0.0), LateCue("Verse", 64.0),
                                       LateCue("Chorus", 128.0)])
        response, _ = self._send(song, "create_cue_point",
                                 {"time": 326.0, "name": "MUTE (bar 82 beat 3)"})
        assert response == {
            "status": "success",
            "result": {"time": 326.0, "name": "MUTE (bar 82 beat 3)"},
        }
        assert song.toggle_calls == [326.0]
        assert [(cp.time, cp.name) for cp in song.cue_points] == [
            (0.0, "Intro"), (64.0, "Verse"), (128.0, "Chorus"), (326.0, "MUTE (bar 82 beat 3)")]

    def test_create_without_name_returns_lives_default_name(self):
        song = LateCueSong(current_song_time=12.5,
                           cue_points=[LateCue("1", 0.0), LateCue("2", 16.0), LateCue("3", 32.0)])
        response, _ = self._send(song, "create_cue_point", {"time": 326.0, "name": ""})
        assert response == {"status": "success", "result": {"time": 326.0, "name": "4"}}
        assert song.toggle_calls == [326.0]

    def test_create_waits_multiple_ticks_when_live_is_slow(self):
        song = LateCueSong(current_song_time=10.0, playhead_delay=3)
        response, _ = self._send(song, "create_cue_point", {"time": 326.0, "name": "Bridge"})
        assert response == {"status": "success", "result": {"time": 326.0, "name": "Bridge"}}
        assert song.toggle_calls == [326.0]

    def test_create_refuses_when_playhead_never_moves(self):
        song = LateCueSong(current_song_time=323.717, playhead_stuck=True)
        response, _ = self._send(song, "create_cue_point", {"time": 326.0, "name": "MUTE"})
        assert response["status"] == "error"
        assert "Playhead did not move" in response["message"]
        assert "323.717" in response["message"]
        assert song.toggle_calls == []
        assert song.cue_points == ()

    def test_create_fails_when_toggle_creates_no_cue(self):
        song = LateCueSong(current_song_time=0.0, toggle_mode="noop")
        response, _ = self._send(song, "create_cue_point", {"time": 326.0, "name": "MUTE"})
        assert response["status"] == "error"
        assert "was not created at requested beat 326.0" in response["message"]

    def test_create_fails_when_cue_lands_at_wrong_beat(self):
        song = LateCueSong(current_song_time=0.0, toggle_mode="wrong_time", stray_time=323.717)
        response, _ = self._send(song, "create_cue_point", {"time": 326.0, "name": "MUTE"})
        assert response["status"] == "error"
        assert "landed at beat 323.717 instead of requested beat 326.0" in response["message"]

    def test_create_fails_when_name_does_not_stick(self):
        song = LateCueSong(current_song_time=0.0, refuse_rename=True)
        response, _ = self._send(song, "create_cue_point", {"time": 326.0, "name": "MUTE"})
        assert response["status"] == "error"
        assert "name did not stick" in response["message"]
        assert "expected 'MUTE', got '1'" in response["message"]

    def test_create_fails_when_cue_disappears_after_naming(self):
        song = LateCueSong(current_song_time=0.0, drop_after_rename=True)
        response, _ = self._send(song, "create_cue_point", {"time": 326.0, "name": "MUTE"})
        assert response["status"] == "error"
        assert "disappeared after naming" in response["message"]

    def test_create_refuses_negative_time(self):
        song = LateCueSong()
        response, _ = self._send(song, "create_cue_point", {"time": -4.0, "name": "Bad"})
        assert response["status"] == "error"
        assert "must be >= 0" in response["message"]
        assert song.toggle_calls == []

    def test_create_refuses_cue_appearing_while_waiting(self):
        song = LateCueSong(current_song_time=0.0,
                           inject_cue_on_commit=LateCue("Raced", 326.0))
        response, _ = self._send(song, "create_cue_point", {"time": 326.0, "name": "MUTE"})
        assert response["status"] == "error"
        assert "already exists at this position: Raced" in response["message"]
        assert song.toggle_calls == []

    def test_delete_removes_only_target_even_when_playhead_sits_on_another_cue(self):
        song = LateCueSong(
            current_song_time=0.0,
            cue_points=[LateCue("Intro", 0.0), LateCue("MUTE (bar 82 beat 3)", 326.0),
                        LateCue("Outro", 400.0)],
        )
        response, _ = self._send(song, "delete_cue_point", {"time": 326.0})
        assert response == {
            "status": "success",
            "result": {"deleted": True, "time": 326.0, "name": "MUTE (bar 82 beat 3)"},
        }
        assert song.toggle_calls == [326.0]
        assert [(cp.time, cp.name) for cp in song.cue_points] == [
            (0.0, "Intro"), (400.0, "Outro")]

    def test_delete_uses_exact_cue_time_within_tolerance(self):
        song = LateCueSong(current_song_time=0.0, cue_points=[LateCue("Pickup", 326.0)])
        response, _ = self._send(song, "delete_cue_point", {"time": 326.002})
        assert response == {
            "status": "success",
            "result": {"deleted": True, "time": 326.0, "name": "Pickup"},
        }
        assert song.toggle_calls == [326.0]
        assert song.cue_points == ()

    def test_delete_refuses_when_no_cue_exists_at_time(self):
        song = LateCueSong(current_song_time=0.0, cue_points=[LateCue("Intro", 0.0)])
        response, _ = self._send(song, "delete_cue_point", {"time": 326.0})
        assert response["status"] == "error"
        assert "No cue point at this position" in response["message"]
        assert song.toggle_calls == []
        assert [(cp.time, cp.name) for cp in song.cue_points] == [(0.0, "Intro")]

    def test_delete_refuses_negative_time(self):
        song = LateCueSong(cue_points=[LateCue("Intro", 0.0)])
        response, _ = self._send(song, "delete_cue_point", {"time": -1.0})
        assert response["status"] == "error"
        assert "must be >= 0" in response["message"]
        assert song.toggle_calls == []

    def test_delete_refuses_when_playhead_never_moves(self):
        song = LateCueSong(
            current_song_time=0.0,
            cue_points=[LateCue("Intro", 0.0), LateCue("Drop", 326.0)],
            playhead_stuck=True,
        )
        response, _ = self._send(song, "delete_cue_point", {"time": 326.0})
        assert response["status"] == "error"
        assert "Playhead did not move" in response["message"]
        assert song.toggle_calls == []
        assert [(cp.time, cp.name) for cp in song.cue_points] == [(0.0, "Intro"), (326.0, "Drop")]

    def test_delete_fails_when_toggle_does_not_remove_cue(self):
        song = LateCueSong(
            current_song_time=0.0,
            cue_points=[LateCue("Intro", 0.0), LateCue("Drop", 326.0)],
            toggle_mode="noop",
        )
        response, _ = self._send(song, "delete_cue_point", {"time": 326.0})
        assert response["status"] == "error"
        assert "was not deleted" in response["message"]

    def test_delete_fails_when_wrong_cue_is_deleted(self):
        song = LateCueSong(
            current_song_time=0.0,
            cue_points=[LateCue("Intro", 0.0), LateCue("Drop", 326.0)],
            toggle_mode="delete_wrong",
        )
        response, _ = self._send(song, "delete_cue_point", {"time": 326.0})
        assert response["status"] == "error"
        assert "Deleted wrong cue point 'Intro' at beat 0.0" in response["message"]

    def test_delete_fails_when_stray_cue_appears(self):
        song = LateCueSong(
            current_song_time=0.0,
            cue_points=[LateCue("Intro", 0.0), LateCue("Drop", 326.0)],
            toggle_mode="delete_adds_stray",
        )
        response, _ = self._send(song, "delete_cue_point", {"time": 326.0})
        assert response["status"] == "error"
        assert "Unexpected cue points after deleting 'Drop'" in response["message"]

    def test_cue_snapshots_match_detects_name_mismatch_with_same_length(self):
        assert AbletonMCP._cue_snapshots_match([(0.0, "A")], [(0.0, "A")]) is True
        assert AbletonMCP._cue_snapshots_match([(0.0, "A")], [(0.0, "B")]) is False
        assert AbletonMCP._cue_snapshots_match([(0.0, "A")], [(1.0, "A")]) is False
        assert AbletonMCP._cue_snapshots_match([(0.0, "A")], []) is False

    def test_create_zooms_arranger_and_retries_when_adaptive_grid_snaps(self):
        song = LateCueSong(current_song_time=323.717, grid_beats=4.0)
        zoom_level = [0]
        visible = ["Session"]
        zoom_calls = []
        show_calls = []

        class FakeView:
            def is_view_visible(self, name):
                return visible[0] == name

            def show_view(self, name):
                show_calls.append(name)
                visible[0] = name

            def zoom_view(self, direction, view_name, animate):
                zoom_calls.append((direction, view_name, animate))
                if direction == 3:
                    zoom_level[0] += 1
                elif direction == 2:
                    zoom_level[0] -= 1
                song.grid_beats = 0.25 if zoom_level[0] >= 10 else 4.0

        script = make_script(song)
        script.application = lambda: types.SimpleNamespace(view=FakeView())
        script.schedule_message = committing_schedule(song)

        response = script._process_command({
            "type": "create_cue_point",
            "params": {"time": 326.0, "name": "MUTE (bar 82 beat 3)"},
        })
        assert response == {
            "status": "success",
            "result": {"time": 326.0, "name": "MUTE (bar 82 beat 3)"},
        }
        assert [(cp.time, cp.name) for cp in song.cue_points] == [(326.0, "MUTE (bar 82 beat 3)")]
        assert zoom_level[0] == 0
        assert visible[0] == "Session"
        assert show_calls == ["Arranger", "Session"]
        assert sum(1 for d, _, _ in zoom_calls if d == 3) == 15
        assert sum(1 for d, _, _ in zoom_calls if d == 2) == 15

    def test_create_cleans_up_stray_and_fails_when_grid_still_snaps_after_zoom(self):
        song = LateCueSong(current_song_time=0.0, grid_beats=4.0)
        zoom_calls = []

        class FixedGridView:
            def is_view_visible(self, name):
                return name == "Arranger"

            def show_view(self, name):
                raise AssertionError("Arranger already visible")

            def zoom_view(self, direction, view_name, animate):
                zoom_calls.append(direction)

        script = make_script(song)
        script.application = lambda: types.SimpleNamespace(view=FixedGridView())
        script.schedule_message = committing_schedule(song)

        response = script._process_command({
            "type": "create_cue_point",
            "params": {"time": 326.0, "name": "MUTE"},
        })
        assert response["status"] == "error"
        assert "landed at beat 328.0 instead of requested beat 326.0" in response["message"]
        assert song.cue_points == ()
        assert zoom_calls.count(3) == 15 and zoom_calls.count(2) == 15

    def test_arranger_zoom_view_returns_none_without_zoom_capability(self):
        script = make_script(LateCueSong())
        assert script._arranger_zoom_view() is None
        script.application = lambda: types.SimpleNamespace(view=types.SimpleNamespace())
        assert script._arranger_zoom_view() is None
