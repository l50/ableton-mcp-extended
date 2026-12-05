"""Track duplication tests: all Live and UI access is faked."""
import copy
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from MCP_Server.tools import tracks
from tests.unit.test_select_track import _make_script


class Track:
    def __init__(self):
        self.name = "Guitar"
        self.devices = ["amp", "delay"]
        self.pan, self.volume, self.input = .3, .7, "Input 1"
        self.arm = self.solo = self.mute = True
        self.arrangement_clips = ["a", "b", "c"]
        self.take_lanes = [["take 1"], ["take 2"]]

    def delete_clip(self, clip):
        self.arrangement_clips.remove(clip)


class Song:
    def __init__(self):
        self.tracks = [Track()]
        self.return_tracks = []
        self.is_playing = self.record_mode = self.session_record = False

    def duplicate_track(self, index):
        self.tracks.insert(index + 1, copy.deepcopy(self.tracks[index]))


@pytest.mark.parametrize("clear", [False, True])
def test_remote_duplicate_copies_only_source_and_clears_arrangement(clear):
    song = Song()
    before = copy.deepcopy(song.tracks[0].__dict__)
    script = _make_script(song)
    result = script._duplicate_track({"track_index": 0, "name": "New", "clear_clips": clear})
    assert result == {"track_index": 1, "name": "New"}
    assert song.tracks[0].__dict__ == before
    new = song.tracks[1]
    assert (new.devices, new.pan, new.volume, new.input) == (before["devices"], .3, .7, "Input 1")
    assert new.arrangement_clips == ([] if clear else before["arrangement_clips"])
    assert not new.arm and not new.solo and not new.mute
    assert new.take_lanes == before["take_lanes"]


@pytest.mark.parametrize("flag", ["is_playing", "record_mode", "session_record"])
def test_remote_refuses_transport_before_mutation(flag):
    song = Song()
    setattr(song, flag, True)
    with pytest.raises(RuntimeError, match="playing or recording"):
        _make_script(song)._duplicate_track({"track_index": 0})
    assert len(song.tracks) == 1


def test_tool_clears_only_copy_take_lanes(monkeypatch):
    song = Song()
    script = _make_script(song)
    before = copy.deepcopy(song.tracks[0].__dict__)
    class Live:
        def send_command(self, command, params):
            if command == "duplicate_track":
                return script._duplicate_track(params)
            assert command == "get_take_lanes"
            assert params == {"track_index": 1}
            return {"take_lanes": [{"clips": list(lane)} for lane in song.tracks[1].take_lanes]}
    live = Live()
    monkeypatch.setattr(tracks.connection, "get_ableton_connection", lambda: live)
    def delete_clip(track, lane, clip, **kwargs):
        assert (track, lane, clip) == (2, 1, 1)
        song.tracks[1].take_lanes[0].pop(0)
        return {"ok": True}
    def delete_lane(track, lane, **kwargs):
        assert (track, lane) == (2, 1)
        song.tracks[1].take_lanes.pop(0)
        return {"ok": True}
    monkeypatch.setattr(tracks.live_take_lane_delete, "delete_take_lane_clip", delete_clip)
    monkeypatch.setattr(tracks.live_take_lane_delete, "delete_take_lane", delete_lane)
    result = json.loads(tracks.duplicate_track(None, 1, "Copy", True, True))
    assert result == {"ok": True, "track_index": 2, "name": "Copy"}
    assert song.tracks[0].__dict__ == before
    assert not song.tracks[1].arrangement_clips and not song.tracks[1].take_lanes


def test_lane_failure_reports_created_copy(monkeypatch):
    live = SimpleNamespace(send_command=MagicMock(side_effect=[
        {"track_index": 1, "name": "Copy"}, {"take_lanes": [{"clips": []}]}]))
    monkeypatch.setattr(tracks.connection, "get_ableton_connection", lambda: live)
    monkeypatch.setattr(tracks.live_take_lane_delete, "delete_take_lane", lambda *a, **kw: {"ok": False, "error": "refused"})
    result = json.loads(tracks.duplicate_track(None, 1, clear_take_lanes=True))
    assert result["ok"] is False and result["track_index"] == 2 and "refused" in result["error"]


def test_default_does_not_clear_or_rename(monkeypatch):
    song = Song()
    script = _make_script(song)
    live = SimpleNamespace(send_command=MagicMock(side_effect=lambda cmd, params: script._duplicate_track(params)))
    monkeypatch.setattr(tracks.connection, "get_ableton_connection", lambda: live)
    result = json.loads(tracks.duplicate_track(None, 1))
    assert result["name"] == "Guitar" and result["track_index"] == 2
    assert song.tracks[1].arrangement_clips == ["a", "b", "c"]
    assert song.tracks[1].take_lanes == [["take 1"], ["take 2"]]
    assert live.send_command.call_count == 1
