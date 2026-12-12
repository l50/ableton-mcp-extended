"""Audio take-lane creation with a fake song, without Live or UI access."""
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.unit.test_take_lanes import Clip, Lane, script  # noqa: F401


def command(script, tool, **params):
    return script._process_command({'type': tool, 'params': dict(track_index=0, **params)})


class ImportedClip(Clip):
    def __init__(self, path, position):
        super().__init__('Imported', position, position + 120)
        self.file_path = path
        self.looping = True
        # Simulate a recorded file opening on its last pass.
        self.loop_start = 40.
        self.loop_end = 60.
        self.start_marker = 40.
        self.end_marker = 60.


@pytest.fixture
def target(script, tmp_path):
    track = script._song.tracks[0]
    track.has_audio_input = True
    track.has_midi_input = False
    track.create_take_lane = MagicMock(side_effect=lambda: track.take_lanes.append(Lane('Lane')))
    lane = track.take_lanes[2]

    def create(path, position):
        clip = ImportedClip(path, position)
        lane.arrangement_clips.append(clip)
        return clip

    lane.create_audio_clip = MagicMock(side_effect=create)
    path = tmp_path / 'recorded.wav'
    path.write_bytes(b'fake audio: file validation only')
    return SimpleNamespace(script=script, track=track, lane=lane,
                           params=dict(lane_index=2, file_path=str(path), position=16.,
                                       start_marker=4., end_marker=8., name='Take 1'))


def test_insert_returns_new_index_and_count(target):
    result = command(target.script, 'insert_take_lane')
    assert result == {'status': 'success', 'result': {'track_index': 0, 'lane_index': 3,
                                                    'lane_count': 4}}
    target.track.create_take_lane.assert_called_once_with()


def test_create_sets_window_and_returns_listing(target):
    main = [dict(c.__dict__) for c in target.track.arrangement_clips]
    result = command(target.script, 'create_take_lane_audio_clip', **target.params)
    assert result['status'] == 'success', result
    clip = result['result']['clip']
    listing = command(target.script, 'get_take_lanes')['result']
    assert clip == listing['take_lanes'][2]['clips'][0]
    assert (clip['start'], clip['start_marker'], clip['end_marker'], clip['name'], clip['file']) == (
        16., 4., 8., 'Take 1', target.params['file_path'])
    created = target.lane.arrangement_clips[0]
    assert (created.loop_start, created.loop_end, created.looping) == (4., 8., False)
    assert [dict(c.__dict__) for c in target.track.arrangement_clips] == main


@pytest.mark.parametrize('updates', [dict(lane_index=-1), dict(lane_index=3),
    dict(lane_index=True), dict(lane_index=0.5), dict(file_path='/missing/audio.wav'),
    dict(start_marker=9., end_marker=8.), dict(start_marker=8., end_marker=8.),
    dict(start_marker=-1.), dict(position=-1.), dict(position=float('nan')),
    dict(end_marker=float('inf')), dict(name=None)])
def test_bad_request_never_creates(target, updates):
    params = dict(target.params, **updates)
    reply = command(target.script, 'create_take_lane_audio_clip', **params)
    assert reply['status'] == 'error', reply
    target.lane.create_audio_clip.assert_not_called()
    target.track.create_take_lane.assert_not_called()


@pytest.mark.parametrize('index', [-1, 1, True, 0.5])
@pytest.mark.parametrize('tool', ['insert_take_lane', 'create_take_lane_audio_clip'])
def test_invalid_track_never_mutates(target, index, tool):
    params = dict(target.params) if tool == 'create_take_lane_audio_clip' else {}
    reply = target.script._process_command({'type': tool, 'params': dict(params, track_index=index)})
    assert reply['status'] == 'error', reply
    target.lane.create_audio_clip.assert_not_called()
    target.track.create_take_lane.assert_not_called()


def test_midi_track_refused_for_audio_clip(target):
    target.track.has_audio_input = False
    target.track.has_midi_input = True
    reply = command(target.script, 'create_take_lane_audio_clip', **target.params)
    assert reply['status'] == 'error'
    assert 'audio track' in reply['message']
    target.lane.create_audio_clip.assert_not_called()


def test_insert_on_midi_track(target):
    target.track.has_audio_input = False
    target.track.has_midi_input = True
    result = command(target.script, 'insert_take_lane')
    assert result == {'status': 'success', 'result': {'track_index': 0, 'lane_index': 3,
                                                    'lane_count': 4}}
    target.track.create_take_lane.assert_called_once_with()


@pytest.mark.parametrize('existing', [(64., 68.), (12., 20.)])
def test_lane_clip_after_position_refused(target, existing):
    kept = Clip('Earlier take', *existing)
    target.lane.arrangement_clips.append(kept)
    reply = command(target.script, 'create_take_lane_audio_clip', **target.params)
    assert reply['status'] == 'error', reply
    assert 'Earlier take' in reply['message']
    # The MCP tool numbers lanes from 1, so zero-based lane 2 is "Take lane 3".
    assert reply['message'].startswith('Take lane 3 ')
    target.lane.create_audio_clip.assert_not_called()
    assert target.lane.arrangement_clips == [kept]


def test_lane_out_of_range_reports_one_based(target):
    # Three lanes exist; the tool's lane 4 arrives as zero-based 3.
    reply = command(target.script, 'create_take_lane_audio_clip', **dict(target.params, lane_index=3))
    assert reply['status'] == 'error'
    assert 'Take lane 4 out of range (the track has 3)' in reply['message']


def test_lane_clip_before_position_allowed(target):
    target.lane.arrangement_clips.append(Clip('Earlier take', 0., 16.))
    reply = command(target.script, 'create_take_lane_audio_clip', **target.params)
    assert reply['status'] == 'success', reply
    assert reply['result']['clip']['clip_index'] == 1


def test_window_failure_keeps_clip_and_hints(target):
    def fail(windows):
        yield
        raise RuntimeError('end_marker past file length')

    target.script._apply_windows = fail
    reply = command(target.script, 'create_take_lane_audio_clip', **target.params)
    assert reply['status'] == 'error'
    assert 'end_marker past file length' in reply['message']
    assert 'clip left in place' in reply['message']
    assert len(target.lane.arrangement_clips) == 1


def test_wrong_readback_is_error_without_deletion(target):
    original = target.script._apply_windows

    def wrong(windows):
        yield from original(windows)
        windows[0][0].start_marker = 40.

    target.script._apply_windows = wrong
    reply = command(target.script, 'create_take_lane_audio_clip', **target.params)
    assert reply['status'] == 'error'
    assert 'read-back' in reply['message']
    assert len(target.lane.arrangement_clips) == 1
    assert len(target.track.arrangement_clips) == 1


def test_tool_translates_indices(monkeypatch):
    from MCP_Server import connection
    from MCP_Server.tools import take_lanes
    conn = MagicMock()
    conn.send_command.return_value = {'track_index': 0, 'lane_index': 2, 'lane_count': 3}
    monkeypatch.setattr(connection, 'get_ableton_connection', lambda: conn)
    assert json.loads(take_lanes.insert_take_lane(None, 1)) == {
        'track_index': 1, 'lane_index': 3, 'lane_count': 3}
    conn.send_command.return_value = {'track_index': 0, 'lane_index': 2,
                                     'clip': {'clip_index': 0, 'start_marker': 4.}}
    reply = json.loads(take_lanes.create_take_lane_audio_clip(None, 1, 3, '/a.wav', 16, 4, 8, 'Take'))
    assert reply['clip'] == {'clip_index': 1, 'start_marker': 4.}
    conn.send_command.assert_called_with('create_take_lane_audio_clip', {
        'track_index': 0, 'lane_index': 2, 'file_path': '/a.wav', 'position': 16.,
        'start_marker': 4., 'end_marker': 8., 'name': 'Take'})
